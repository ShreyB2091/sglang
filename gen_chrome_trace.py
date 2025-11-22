import sqlite3
import argparse
import json
from pathlib import Path
import re

from collections import defaultdict
from telnetlib import NAOVTD

_PID_TO_DEVICE = None

def parse_args():
    parser = argparse.ArgumentParser(description='Convert nsight systems sqlite output to Google Event Trace compatible JSON.')
    parser.add_argument("-f", '--filename', help="Path to the input sqlite file.", required=True)
    parser.add_argument("-o", "--output", help="Output file name, default to same as input with .json extension.")
    parser.add_argument("-t", "--activity-type", help="Type of activities shown. Default to all.", default=["kernel", "nvtx-kernel"], choices=['kernel', 'nvtx', "nvtx-kernel", "cuda-api"], nargs="+")
    parser.add_argument("--nvtx-event-prefix", help="Filter NVTX events by their names' prefix.", type=str, nargs="*")
    parser.add_argument("--nvtx-color-scheme", help="""Color scheme for NVTX events.
                                                    Accepts a dict mapping a string to one of chrome tracing colors.
                                                    Events with names containing the string will be colored.
                                                    E.g. {"send": "thread_state_iowait", "recv": "thread_state_iowait", "compute": "thread_state_running"}
                                                    For details of the color scheme, see links in https://github.com/google/perfetto/issues/208
                                                    """, type=json.loads, default={})
    args = parser.parse_args()
    if args.output is None:
        args.output = Path(args.filename).with_suffix(".json")
    return args

class ActivityType:
    KERNEL = "kernel"
    NVTX_CPU = "nvtx"
    NVTX_KERNEL = "nvtx-kernel"
    CUDA_API = "cuda-api"

def munge_time(t):
    """Take a timestamp from nsys (ns) and convert it into us (the default for chrome://tracing)."""
    # For strict correctness, divide by 1000, but this reduces accuracy
    return t / 1000.

# For reference of the schema, see
# https://docs.nvidia.com/nsight-systems/UserGuide/index.html#exporter-sqlite-schema

def parse_nvtx_events(conn: sqlite3.Connection):
    query = """
    SELECT e.start, s.value AS text 
    FROM NVTX_EVENTS AS e 
    LEFT JOIN StringIds AS s ON e.textId = s.id 
    WHERE e.eventType == 34
    ORDER BY e.start;
    """
    
    # Map request IDs to simple integers
    req_id_map = {}
    next_id = 1
    
    # Track request states: {req_id: {'queued': ts, 'scheduled': ts, 'finished': ts}}
    req_states = {}
    
    # Parse all events and build state machine
    for row in conn.execute(query):
        text = row['text']
        if not text or 'DSCHED:' not in text:
            continue
            
        # Parse the text to extract event type and request ID
        parts = text.split(':')
        if len(parts) < 3:
            continue
            
        event_type = parts[1].strip()  # REQ_QUEUED, REQ_SCHEDULED, REQ_FINISHED
        req_id = parts[2].strip().split(':')[0]  # Extract just the ID, ignore extra fields
        
        # Map request ID to simple integer
        if req_id not in req_id_map:
            req_id_map[req_id] = next_id
            next_id += 1
            req_states[req_id] = {}
        
        # Store timestamp for this event type
        timestamp = munge_time(row['start'])
        if event_type == 'REQ_QUEUED':
            req_states[req_id]['queued'] = timestamp
        elif event_type == 'REQ_SCHEDULED':
            req_states[req_id]['scheduled'] = timestamp
        elif event_type == 'REQ_FINISHED':
            req_states[req_id]['finished'] = timestamp
    
    # Generate Chrome trace events with duration blocks
    events = []
    for req_id, states in req_states.items():
        numeric_id = req_id_map[req_id]
        
        # Queue duration: REQ_QUEUED to REQ_SCHEDULED
        if 'queued' in states and 'scheduled' in states:
            queue_event = {
                "pid": 0,
                "tid": numeric_id,
                "name": f"Request {numeric_id} - Queued",
                "ph": "X",  # Complete event with duration
                "cat": "nvtx",
                "ts": states['queued'],
                "dur": states['scheduled'] - states['queued'],
                "args": {"req_id": req_id, "numeric_id": numeric_id}
            }
            queue_event["cname"] = "thread_state_runnable"  # Yellow
            events.append(queue_event)
        
        # Execution duration: REQ_SCHEDULED to REQ_FINISHED
        if 'scheduled' in states and 'finished' in states:
            exec_event = {
                "pid": 0,
                "tid": numeric_id,
                "name": f"Request {numeric_id} - Executing",
                "ph": "X",  # Complete event with duration
                "cat": "nvtx",
                "ts": states['scheduled'],
                "dur": states['finished'] - states['scheduled'],
                "args": {"req_id": req_id, "numeric_id": numeric_id}
            }
            exec_event["cname"] = "good"  # Green
            events.append(exec_event)
    
    return events

def parse_all_events(conn: sqlite3.Connection):
    nvtx_events = parse_nvtx_events(conn)
    return nvtx_events

def nsys2json():
    args = parse_args()
    conn = sqlite3.connect(args.filename)
    conn.row_factory = sqlite3.Row

    strings = {}
    for r in conn.execute("SELECT id, value FROM StringIds"):
        strings[r["id"]] = r["value"]

    traceEvents = parse_all_events(conn)
    
    # make the timelines appear in pid and tid order
    traceEvents.sort(key=lambda x: x["ts"])

    with open(args.output, 'w') as f:
        json.dump(traceEvents, f)

if __name__ == "__main__":
    nsys2json()

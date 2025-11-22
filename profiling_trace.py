import sqlite3
import argparse
import json
from collections import defaultdict

def parse_args():
    parser = argparse.ArgumentParser(description='Convert nsight systems sqlite output to Google Event Trace compatible JSON.')
    parser.add_argument("-f", '--prefill-db', help="Path to the prefill sqlite file.", required=True)
    parser.add_argument("-d", '--decode-db', help="Path to the decode sqlite file.", required=True)
    parser.add_argument("-o", "--output", help="Output file name.", required=True)
    return parser.parse_args()

def munge_time(t):
    """Convert timestamp from nsys (ns) to us for chrome://tracing."""
    return t / 1000.

def parse_nvtx_ranges(conn: sqlite3.Connection, source_prefix, req_id_map, next_req_id):
    """Parse NVTX ranges (eventType 60) for request states and batches."""
    # Query for ranges (start/end pairs)
    range_query = """
    SELECT e.start, e.end, s.value AS text 
    FROM NVTX_EVENTS AS e 
    LEFT JOIN StringIds AS s ON e.textId = s.id 
    WHERE e.eventType == 60
    ORDER BY e.start;
    """
    
    # Query for marks
    mark_query = """
    SELECT e.start, s.value AS text 
    FROM NVTX_EVENTS AS e 
    LEFT JOIN StringIds AS s ON e.textId = s.id 
    WHERE e.eventType == 34
    ORDER BY e.start;
    """
    
    # Map request IDs to simple integers (shared across prefill/decode)
    # req_id_map = {}
    # next_req_id = [1]  # Use list for mutable closure
    
    # Track request state ranges
    req_ranges = defaultdict(list)  # {req_id: [{'state': 'QUEUED', 'start': ts, 'end': ts}, ...]}
    
    # Track batch start/end marks
    batch_starts = {}  # {batch_id: {'ts': timestamp, 'info': batch_info}}
    batch_events = []
    
    # Parse ranges for request states
    for row in conn.execute(range_query):
        text = row['text']
        if not text or 'DSCHED:' not in text:
            continue
        
        parts = text.split(':')
        if len(parts) < 3:
            continue
        
        event_category = parts[1].strip()
        
        # Handle request states
        if event_category in ['REQ_QUEUED', 'REQ_SCHEDULED', 'REQ_PREEMPTED', 'REQ_EXECUTING']:
            req_id = parts[2].strip().split(':')[0]
            
            # Map request ID to integer
            if req_id not in req_id_map:
                req_id_map[req_id] = next_req_id
                next_req_id += 1
            
            state = event_category.replace('REQ_', '')
            req_ranges[req_id].append({
                'state': state,
                'start': munge_time(row['start']),
                'end': munge_time(row['end']) if row['end'] else None
            })
    
    # Parse marks for batch start/end
    for row in conn.execute(mark_query):
        text = row['text']
        if not text or 'DSCHED:' not in text:
            continue
        
        parts = text.split(':')
        if len(parts) < 3:
            continue
        
        event_category = parts[1].strip()
        
        if event_category == 'BATCH_START':
            # Parse batch info
            batch_info = {}
            for part in parts[2:]:
                if '=' in part:
                    key, value = part.split('=', 1)
                    batch_info[key.strip()] = value.strip()
            
            batch_id = batch_info.get('batch_id', 'unknown')
            batch_starts[batch_id] = {
                'ts': munge_time(row['start']),
                'info': batch_info
            }
        
        elif event_category == 'BATCH_END':
            # Parse batch info
            batch_info = {}
            for part in parts[2:]:
                if '=' in part:
                    key, value = part.split('=', 1)
                    batch_info[key.strip()] = value.strip()
            
            batch_id = batch_info.get('batch_id', 'unknown')
            
            # Match with corresponding start
            if batch_id in batch_starts:
                start_data = batch_starts[batch_id]
                # Merge info from start and end
                combined_info = {**start_data['info'], **batch_info}
                
                batch_events.append({
                    'batch_id': source_prefix + batch_id,
                    'start': start_data['ts'],
                    'end': munge_time(row['start']),
                    'info': combined_info,
                    'source': source_prefix
                })
                
                # Clean up
                del batch_starts[batch_id]
            else:
                print(f"Warning: BATCH_END for {batch_id} without matching BATCH_START")
    
    # Warn about unmatched starts
    for batch_id in batch_starts:
        print(f"Warning: BATCH_START for {batch_id} without matching BATCH_END")
    
    return req_id_map, req_ranges, batch_events


def generate_trace_events(prefill_data, decode_data):
    """Generate Chrome trace events from parsed data."""
    events = []
    
    # Combine request maps
    req_id_map_prefill, req_ranges_prefill, batch_events_prefill = prefill_data
    req_id_map_decode, req_ranges_decode, batch_events_decode = decode_data
    
    # Merge request ID maps (decode continues from prefill numbering)
    combined_req_map = dict(req_id_map_prefill)
    max_id = max(combined_req_map.values()) if combined_req_map else 0
    for req_id, _ in req_id_map_decode.items():
        if req_id not in combined_req_map:
            max_id += 1
            combined_req_map[req_id] = max_id
    
    # Color scheme
    colors = {
        'QUEUED': 'thread_state_runnable',      # Yellow
        'SCHEDULED': 'good',                     # Green
        'EXECUTING': 'good',                     # Green
        'PREEMPTED': 'terrible',                 # Red
    }
    
    # Generate request events (prefill)
    for req_id, ranges in req_ranges_prefill.items():
        numeric_id = combined_req_map[req_id]
        for rng in ranges:
            if rng['end']:
                events.append({
                    "pid": 0,
                    "tid": numeric_id,
                    "name": f"Req {numeric_id} - {rng['state']} (P)",
                    "ph": "X",
                    "cat": "request",
                    "ts": rng['start'],
                    "dur": rng['end'] - rng['start'],
                    "cname": colors.get(rng['state'], 'grey'),
                    "args": {"req_id": req_id, "numeric_id": numeric_id, "state": rng['state'], "source": "prefill"}
                })
    
    # Generate request events (decode)
    for req_id, ranges in req_ranges_decode.items():
        numeric_id = combined_req_map[req_id]
        for rng in ranges:
            if rng['end']:
                events.append({
                    "pid": 0,
                    "tid": numeric_id,
                    "name": f"Req {numeric_id} - {rng['state']} (D)",
                    "ph": "X",
                    "cat": "request",
                    "ts": rng['start'],
                    "dur": rng['end'] - rng['start'],
                    "cname": colors.get(rng['state'], 'grey'),
                    "args": {"req_id": req_id, "numeric_id": numeric_id, "state": rng['state'], "source": "decode"}
                })
    
    # Use high TID values for batches (separate from requests)
    PREFILL_BATCH_TID = 1000000
    DECODE_BATCH_TID = 1000001
    
    # Generate batch events (prefill)
    for batch in batch_events_prefill:
        if batch['end']:
            events.append({
                "pid": 0,
                "tid": PREFILL_BATCH_TID,
                "name": f"Batch {batch['batch_id']}",
                "ph": "X",
                "cat": "batch",
                "ts": batch['start'],
                "dur": batch['end'] - batch['start'],
                "cname": "thread_state_iowait",
                "args": batch['info']
            })
    
    # Generate batch events (decode)
    for batch in batch_events_decode:
        if batch['end']:
            events.append({
                "pid": 0,
                "tid": DECODE_BATCH_TID,
                "name": f"Batch {batch['batch_id']}",
                "ph": "X",
                "cat": "batch",
                "ts": batch['start'],
                "dur": batch['end'] - batch['start'],
                "cname": "thread_state_iowait",
                "args": batch['info']
            })
    
    # Add thread names for clarity
    events.extend([
        {"name": "thread_name", "ph": "M", "pid": 0, "tid": PREFILL_BATCH_TID, 
         "args": {"name": "Prefill Batches"}},
        {"name": "thread_name", "ph": "M", "pid": 0, "tid": DECODE_BATCH_TID, 
         "args": {"name": "Decode Batches"}}
    ])
    
    return events

def nsys2json():
    args = parse_args()
    
    req_id_map = {}
    next_req_id = 1

    # Parse prefill database
    conn_prefill = sqlite3.connect(args.prefill_db)
    conn_prefill.row_factory = sqlite3.Row
    prefill_data = parse_nvtx_ranges(conn_prefill, source_prefix='p', req_id_map=req_id_map, next_req_id=next_req_id)
    conn_prefill.close()
    
    # Parse decode database
    conn_decode = sqlite3.connect(args.decode_db)
    conn_decode.row_factory = sqlite3.Row
    decode_data = parse_nvtx_ranges(conn_decode, source_prefix='d', req_id_map=req_id_map, next_req_id=next_req_id)
    conn_decode.close()
    
    # Generate combined trace
    trace_events = generate_trace_events(prefill_data, decode_data)
    
    # Sort by timestamp
    trace_events.sort(key=lambda x: x.get("ts", 0))
    
    # Write output
    with open(args.output, 'w') as f:
        json.dump(trace_events, f, indent=2)
    
    print(f"Generated combined trace with {len(trace_events)} events")
    print(f"Output written to {args.output}")

if __name__ == "__main__":
    nsys2json()

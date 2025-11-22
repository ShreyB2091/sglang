# NVTX Profiling Guide for SGLang Scheduler

## Overview

This guide explains the NVTX annotations added to the SGLang scheduler for profiling with NVIDIA Nsight Systems. The annotations track request-level lifecycle events and scheduling policy decisions.

## NVTX Annotations Added

### 1. Request Lifecycle Ranges

Each request gets a lifecycle range that spans from reception to completion:

- **Start**: When request is received in `handle_generate_request()` or `handle_embedding_request()`
  - Range name: `REQ_LIFECYCLE:{rid}` (generation) or `REQ_LIFECYCLE_EMBED:{rid}` (embedding)
  - Color: Blue
  - Stored in: `req.nvtx_range_id`

- **End**: When request finishes, is aborted, or encounters an error
  - Location: `stream_output_generation()` for finished requests
  - Location: `abort_request()` for aborted requests

### 2. Request State Marks

Instantaneous events marking state transitions:

| Mark | Description | Color | Location |
|------|-------------|-------|----------|
| `REQ_QUEUED:{rid}` | Request enters waiting queue | Green | `_add_request_to_queue()` |
| `REQ_RETRACTED:{rid}` | Request is retracted (preempted and re-queued) | Orange | `_add_request_to_queue()` |
| `REQ_SCHEDULED:{rid}:priority={p}` | Request is scheduled for execution | Yellow | `get_new_batch_prefill()` |
| `REQ_PREEMPTED:{rid}:priority={p}` | Request is preempted | Red | `get_new_batch_prefill()` |
| `REQ_FINISHED:{rid}:reason={reason}` | Request completes | Purple | `stream_output_generation()` |
| `REQ_ABORTED:{rid}` | Request is aborted | Red | `abort_request()` |

### 3. Scheduling Policy Decisions

Policy-level decisions and events:

| Mark | Description | Color | Location |
|------|-------------|-------|----------|
| `POLICY_CALC_PRIORITY:queue_size={n}:policy={p}` | Priority calculation | Cyan | `get_new_batch_prefill()` |
| `POLICY_PREEMPT_DECISION:incoming_req={rid}:priority={p}:...` | Preemption decision initiated | Magenta | `preempt_to_schedule()` |
| `POLICY_PREEMPT_DECISION:NO_PREEMPTION:...` | Preemption rejected | Gray | `preempt_to_schedule()` |
| `POLICY_PREEMPT_DECISION:PREEMPTING:{n}_reqs:...` | Preemption committed | Orange | `preempt_to_schedule()` |

## Files Modified

1. **`schedule_batch.py`**
   - Added `nvtx_range_id` field to `Req` class

2. **`scheduler.py`**
   - Request lifecycle range start in `handle_generate_request()` and `handle_embedding_request()`
   - State marks in `_add_request_to_queue()`, `get_new_batch_prefill()`, `abort_request()`
   - Policy marks in `get_new_batch_prefill()`

3. **`scheduler_output_processor_mixin.py`**
   - Request completion and lifecycle range end in `stream_output_generation()`

4. **`schedule_policy.py`**
   - Preemption policy decision marks in `preempt_to_schedule()`

## Usage with Nsight Systems

### Profiling Command

```bash
nsys profile -t nvtx,cuda \
  --nvtx-capture-range nvtx \
  --nvtx-capture-range-mode=stop \
  -o sglang_profile \
  python -m sglang.launch_server \
    --model-path <model> \
    --port 30000
```

### Analyzing the Profile

1. **Open the `.nsys-rep` file** in Nsight Systems GUI

2. **Navigate to NVTX Tracks**:
   - You'll see ranges and marks on separate NVTX rows
   - Each request's lifecycle is shown as a horizontal bar
   - State transitions appear as vertical tick marks

3. **Filter by Event Type**:
   - Use the search/filter feature to find specific events:
     - Search for `REQ_LIFECYCLE:` to see all request ranges
     - Search for `REQ_SCHEDULED:` to see scheduling events
     - Search for `POLICY_` to see policy decisions

4. **Analyze Request Patterns**:
   - **Time in Queue**: Distance from `REQ_QUEUED` to `REQ_SCHEDULED`
   - **Execution Time**: Distance from `REQ_SCHEDULED` to `REQ_FINISHED`
   - **Preemption Events**: Look for `REQ_PREEMPTED` marks
   - **Request Overlap**: Multiple `REQ_LIFECYCLE` bars showing concurrency

5. **Debug Scheduling Issues**:
   - Check if high-priority requests are scheduled before low-priority ones
   - Identify requests that are frequently preempted
   - Measure scheduling policy overhead (time between marks)

### Example Queries in Nsight

- **Find all preempted requests**: Filter for marks containing `REQ_PREEMPTED`
- **Analyze priority scheduling**: Look for `POLICY_PREEMPT_DECISION` events
- **Track specific request**: Search for `rid` in NVTX events
- **Measure queue wait time**: Time between `REQ_QUEUED` and `REQ_SCHEDULED` marks

## Color Coding Reference

- **Blue**: Request lifecycle ranges (start)
- **Green**: Request queued
- **Yellow**: Request scheduled
- **Red**: Request preempted or aborted
- **Purple**: Request finished
- **Orange**: Preemption committed, retracted requests
- **Cyan**: Priority calculations
- **Magenta**: Preemption decisions
- **Gray**: Rejected preemption

## Best Practices

1. **Short Profiling Sessions**: NVTX adds minimal overhead, but capture only what you need
2. **Focus on Bottlenecks**: Use marks to identify where requests spend most time
3. **Compare Policies**: Profile with different scheduling policies to compare behavior
4. **Correlate with CUDA**: Enable CUDA tracing to see scheduling vs. GPU execution
5. **Request-Level Analysis**: Use request IDs to track individual requests through the system

## Troubleshooting

### Range Not Closed

If you see unclosed NVTX ranges:
- Check if requests are finishing properly
- Look for exceptions during request processing
- Verify `nvtx.end_range()` is called in all code paths

### Missing Marks

If you don't see expected marks:
- Ensure the code path is being executed
- Check that the request reaches the relevant stage
- Verify NVTX is enabled in your Nsight capture settings

### Too Much Data

If the profile is overwhelming:
- Use shorter test runs
- Filter by specific request IDs
- Focus on specific NVTX event types
- Use Nsight's timeline zoom and filter features

## Example Analysis Workflow

1. **Start profiling**: Run nsys with your workload
2. **Open in Nsight**: Load the `.nsys-rep` file
3. **Identify bottleneck**: Look for long gaps in the timeline
4. **Filter events**: Focus on specific request or policy events
5. **Measure latencies**: Use ruler tool to measure time between marks
6. **Compare requests**: Analyze patterns across multiple requests
7. **Optimize**: Use insights to tune scheduling parameters

## Additional Notes

- The NVTX Python package must be installed: `pip install nvtx`
- NVTX annotations work in both CPU-only and GPU environments
- Minimal performance impact (<1% for typical workloads)
- Compatible with Nsight Systems 2020.3 and later


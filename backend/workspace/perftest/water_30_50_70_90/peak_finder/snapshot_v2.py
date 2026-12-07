import os
root = "/root/perftest/all_v2/results_water_v2"
for sid in sorted(os.listdir(root)):
    d = os.path.join(root, sid)
    if not os.path.isdir(d):
        continue
    files = [f for f in os.listdir(d) if (f.startswith("c") or f.startswith("agent_c")) and f.endswith(".json")]
    print(f"{sid}: {len(files)} 档 -> {sorted(files)}")

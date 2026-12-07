import sys, json
sys.path.insert(0, r'D:\A-lvrong\PythonProject\DeepTutor\backend\workspace\perftest')
from creds import ssh_client, SUDO
cli = ssh_client()
si, so, se = cli.exec_command(f"{SUDO} cat /root/perftest/all_v2/plans/KIMI/S-KIMI-WATER_DS-LIMIT.json")
plan = json.loads(so.read().decode())
print("KIMI-DS plan:")
print(f"  api_key  single: {plan.get('api_key', '')[:20]}...")
print(f"  api_keys count: {len(plan.get('api_keys', []))}")
print(f"  n_keys_to_run: {plan.get('n_keys_to_run', 'unspecified')}")
print(f"  seed_tiers: {plan.get('seed_tiers')}")
print(f"  advisory_cap: {plan.get('advisory_cap')}")
cli.close()

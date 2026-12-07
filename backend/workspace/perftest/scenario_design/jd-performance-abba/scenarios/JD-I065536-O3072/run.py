import sys
from pathlib import Path
SCENARIO_DIR=Path(__file__).resolve().parent
sys.path.insert(0,str(SCENARIO_DIR.parent.parent/"lib"))
from abba_scenario_entry import main
main(SCENARIO_DIR)

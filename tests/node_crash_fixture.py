"""Exit only in the test process. Kill the synthetic render after frame nine."""
import json
import os
from pathlib import Path
import sys
import time

root=Path(sys.argv[1]).resolve()
sys.path.insert(0,str(root/"instrumented"))
from rendash_node.config import Config
from rendash_node.jobs import JobStore

config=Config(sys.argv[2],str(root/"node"),"g"*43)
store=JobStore(config)
store.start()
deadline=time.monotonic()+120
while time.monotonic()<deadline:
    if (root/"ninth").exists() and store.process:
        store.terminate(store.process)
        os._exit(29)
    time.sleep(.01)
store.stop()
raise RuntimeError("Expected the ninth frame")

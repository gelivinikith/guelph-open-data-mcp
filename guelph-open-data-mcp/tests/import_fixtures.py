"""Import a batch of live recordings (made in a browser from the same request list) as fixtures."""
import json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
from replay import FIXTURES, key_hash
n = 0
for src in sys.argv[1:]:
    for rec in json.loads(Path(src).read_text()):
        (FIXTURES / f"{key_hash(rec['key'])}.json").write_text(json.dumps(rec, indent=1, ensure_ascii=False))
        n += 1
print("imported", n)

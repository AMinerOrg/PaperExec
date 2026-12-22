#!/usr/bin/env python3
from pathlib import Path
import sys
root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / 'runtime'))
from paperexec_plugin.runtime_check import require_runtime
require_runtime('host')
from paperexec_plugin.host import main
raise SystemExit(main())

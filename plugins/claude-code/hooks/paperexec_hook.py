#!/usr/bin/env python3
import os
from pathlib import Path
import sys
root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / 'runtime'))
from paperexec_plugin.runtime_check import require_runtime
require_runtime('hooks')
if os.name == 'nt':
    sys.stdin.reconfigure(encoding='utf-8')
    sys.stdout.reconfigure(encoding='utf-8')
from paperexec_plugin.hooks import main
raise SystemExit(main())

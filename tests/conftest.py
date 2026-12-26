"""Make src/ and the project root importable, ahead of any installed package named "cli"."""
import sys
from pathlib import Path

_root = Path(__file__).parent.parent
sys.path.insert(0, str(_root))
sys.path.insert(0, str(_root / 'src'))

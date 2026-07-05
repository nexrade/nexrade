import sys
from pathlib import Path

# Add project root to sys.path for internal imports
# Allows SDK files to use "from utils import common", "from sdk.base import Base"
_root = Path(__file__).resolve().parent.parent.parent.parent
if str(_root) not in sys.path:
    sys.path.insert(0, str(_root))

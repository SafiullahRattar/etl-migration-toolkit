"""Allow `python -m etlmig` as an alternative to the `etlmig` command."""

import sys

from etlmig.cli import main

sys.exit(main())

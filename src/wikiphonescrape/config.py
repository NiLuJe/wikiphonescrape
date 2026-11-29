# SPDX-License-Identifier: BSD-3-Clause
import os
from pathlib import Path
import sys
import warnings

from dotenv import load_dotenv
from loguru import logger
from tqdm import TqdmExperimentalWarning

# Load environment variables from .env file if it exists
load_dotenv()

# Ignore tqdm.rich warnings
warnings.filterwarnings("ignore", category=TqdmExperimentalWarning)

# Except when we don't need to, as color markup parsing is costly,
# and may break if input unwittingly contains markup markers (i.e., square/angle brackets)...
plain_logger = logger
# ...Always enable color in loguru
logger = logger.opt(colors=True)

# Paths
MODULE_ROOT = Path(__file__).resolve().parents[1]
PROJ_ROOT = Path(__file__).resolve().parents[2]
logger.info(t"PROJ_ROOT path is: <magenta>{PROJ_ROOT}</magenta>")

DATA_DIR = PROJ_ROOT / "data"
RAW_DATA_DIR = DATA_DIR / "raw"
INTERIM_DATA_DIR = DATA_DIR / "interim"
PROCESSED_DATA_DIR = DATA_DIR / "processed"
EXTERNAL_DATA_DIR = DATA_DIR / "external"

REPORTS_DIR = PROJ_ROOT / "reports"

INTERIM_SPEAKER_DB = INTERIM_DATA_DIR / "speaker_db.jsonl"
SPEAKER_DB = PROCESSED_DATA_DIR / "speaker_db.jsonl"
PLACES_DB = INTERIM_DATA_DIR / "places_db.jsonl"

# Whether we use rich or tqdm for progress bars,
# as this will affect how we setup loguru so as not to break said progress bars.
PROGRESS_HANDLER = "rich"

match PROGRESS_HANDLER:
	case "tqdm":
		from tqdm.rich import tqdm

		# Configure loguru with tqdm.write
		# c.f., https://github.com/Delgan/loguru/issues/135
		# NOTE: Disable debug logging unless requested
		logger.configure(
			handlers=[
				{
					"sink": lambda msg: tqdm.write(msg, end=""),
					"level": os.environ.get("LOGURU_LEVEL", "INFO"),
					"colorize": sys.stderr.isatty(),
					"enqueue": True,
				}
			]
		)

	case "rich":
		from rich.console import Console
		from rich.text import Text

		# Or with rich.progress
		# c.f., https://github.com/Delgan/loguru/issues/444#issuecomment-2507148185
		console = Console(stderr=True)
		logger.configure(
			handlers=[
				{
					"sink": lambda msg: console.print(Text.from_ansi(msg, end="", tab_size=4), end=""),
					"level": os.environ.get("LOGURU_LEVEL", "INFO"),
					"colorize": console.is_terminal,
					"enqueue": True,
				}
			]
		)

# Add a custom NOTICE level, so we can flag expected filtering passes as something other than a warning,
# but between INFO & SUCCESS, so as not to be spammy with the default level set to SUCCESS.
logger.level("NOTICE", no=22, color="<cyan>", icon="☝")

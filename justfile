# Justfile for wikiphonescrape
# SPDX-License-Identifier: BSD-3-Clause

# Hard tabs, plz.
set indentation := "	"

# Lists & caching, plz.
set unstable
set lists

# We expect basic necessities to actually work...
set shell := ["bash", "-uc"]
set script-interpreter := ["bash", "-ue"]

# Project settings
# We currently prefer Python 3.15...
# ...but the latest orjson wheels require glibc 2.39+, so fallback to 3.14 on older hosts...
# NOTE: We add a clunky ".0" suffix, as semver_matches insists on version following the x.y.z format
#       (but, strangely enough, is fine when the patch-level is ommited from the requirement string...).
GLIBC_VERSION := if os() == "linux" { shell("ldd --version | head -n 1 | awk '{print $NF}'") + ".0" } else { "9.99.99" }
PYTHON_VERSION := if semver_matches(GLIBC_VERSION, ">=2.39") == "true" { "3.15" } else { "3.14" }
S3_BUCKET := "tal-m2-mwphone"

# Show available commands
list:
	@just --list

alias l := list
alias h := list
alias help := list
alias fmt := lint
alias b := build
alias c := clean
alias d := docs-serve
alias t := test
alias tc := type-check

### Project-agnostic recipes
## Linting
# Type check the project with ty
[group('lint')]
type-check:
	uv run --python={{ PYTHON_VERSION }} ty check .

# Type check with concise output (one diagnostic per line)
[group('lint')]
type-check-concise:
	uv run --python={{ PYTHON_VERSION }} ty check --output-format=concise .

# Type check in watch mode (rechecks on file changes)
[group('lint')]
type-check-watch:
	uv run --python={{ PYTHON_VERSION }} ty check --watch .

# Formatting & linting passes
[group('lint')]
format:
	uv run --python={{ PYTHON_VERSION }} ruff format .
	uv run --python={{ PYTHON_VERSION }} ruff check . --fix
	uv run --python={{ PYTHON_VERSION }} ruff check --select I --fix .

# Linting of this very justfile
[group('lint')]
just-format:
	just --fmt

# Run all the formatting, linting and type-checking commands
[group('lint')]
lint: just-format format type-check-concise

## Testing
# Run all the tests for all the supported Python versions
[group('test')]
testall:
	uv run --python={{ PYTHON_VERSION }} pytest .

# Run all the formatting, linting, and testing commands
[group('test')]
qa: lint testall

# Run all the tests, but allow for arguments to be passed
[group('test')]
test *ARGS:
	@echo "Running with arg: {{ ARGS }}"
	uv run --python={{ PYTHON_VERSION }} pytest {{ ARGS }}

# Run all the tests, but on failure, drop into the debugger
[group('test')]
pdb *ARGS:
	@echo "Running with arg: {{ ARGS }}"
	uv run --python={{ PYTHON_VERSION }} pytest --pdb --maxfail=10 {{ ARGS }}

# Run tests with coverage across all supported Python versions
[group('test')]
coverage:
	uv run --python={{ PYTHON_VERSION }} coverage run -m pytest
	uv run --python={{ PYTHON_VERSION }} coverage combine
	uv run --python={{ PYTHON_VERSION }} coverage report
	uv run --python={{ PYTHON_VERSION }} coverage html

## Documentation
# Serve docs locally with live reload
[group('doc')]
docs-serve:
	-lsof -ti :8000 | xargs kill
	uv run --python={{ PYTHON_VERSION }} --group docs zensical serve

# Build docs (strict mode, fails on warnings)
[group('doc')]
docs-build:
	uv run --python={{ PYTHON_VERSION }} --group docs zensical build --clean

## Packaging
# Build the project, useful for checking that packaging is correct
[group('package')]
build:
	rm -rf build
	rm -rf dist
	uv build

## Python setup
# Setup Python environment
[group('setup')]
[script]
requirements:
	uv sync --python={{ PYTHON_VERSION }} --compile-bytecode

	# Patch loguru to use non mp-safe queues for lower overhead (c.f., #1338)
	# NOTE: We do use mp for the audio decoding when exporting the final dataset, so, out this goes...
	#echo "Patching loguru..."
	#if patch --follow-symlinks -sf --dry-run -d .venv/lib/python{{ PYTHON_VERSION }}/site-packages -p1 < scripts/loguru-no-mp-queues.patch ; then
	#	patch --follow-symlinks -d .venv/lib/python{{ PYTHON_VERSION }}/site-packages -p1 < scripts/loguru-no-mp-queues.patch
	#	echo "Successfully patched loguru"
	#else
	#	echo "Failed to patch loguru (already patched?)"
	#fi

## Maintainer recipes
# Update Python dependencies
[group('maintain')]
update-deps:
	uv sync --python={{ PYTHON_VERSION }} -U --compile-bytecode

# Tag, push, and create a GitHub release
[group('maintain')]
release:
	uv run --python={{ PYTHON_VERSION }} scripts/release.py

# Publish to PyPI (manual alternative to GitHub Actions)
[group('maintain')]
publish:
	uv build
	uv publish

# Download data from storage system
[group('maintain')]
sync_data_down: data_dirs
	aws s3 sync \
		s3://{{ S3_BUCKET }}/data/ \
		data/

# Upload data to storage system
[group('maintain')]
sync_data_up:
	aws s3 sync \
		data/ \
		s3://{{ S3_BUCKET }}/data

## Cleanup
# Remove external data dumps
[group('clean')]
clean-dumps:
	rm -rfv data/external/*wiktionary-latest-pages-articles.xml

# Remove all build, test, coverage and Python artifacts
[group('clean')]
clean:
	clean-build
	clean-pyc
	clean-test

# Remove build artifacts
[group('clean')]
clean-build:
	rm -fr build/
	rm -fr dist/
	rm -fr .eggs/
	find . -name '*.egg-info' -exec rm -fr {} +
	find . -name '*.egg' -exec rm -f {} +

# Remove Python file artifacts
[group('clean')]
clean-pyc:
	find . -name '*.pyc' -exec rm -f {} +
	find . -name '*.pyo' -exec rm -f {} +
	find . -name '*~' -exec rm -f {} +
	find . -name '__pycache__' -exec rm -fr {} +

# Remove test and coverage artifacts
[group('clean')]
clean-test:
	rm -f .coverage
	rm -f .coverage.*
	rm -fr htmlcov/
	rm -fr .pytest_cache

### Project-specific recipes
# Create data directory tree
[cache(outputs=prepend("data/", ["external", "raw", "interim", "processed"]))]
[group('data')]
[script]
data_dirs:
	mkdir -p data/{external,raw,interim,processed}

## Wiktionary data
# Grab a fresh Wiktionary dump for a given language (ISO 639-1)
[arg('LANG', pattern='[[:lower:]]{2,3}')]
[cache(outputs=f"data/external/{{ LANG }}wiktionary-latest-pages-articles.xml")]
[group('data')]
[script]
grab_dump LANG: data_dirs
	set -euo pipefail
	echo "Grabbing latest {{ LANG }} Wiktionary dump..."
	wget https://dumps.wikimedia.org/{{ LANG }}wiktionary/latest/{{ LANG }}wiktionary-latest-pages-articles.xml.bz2 -O - | bzcat > data/external/{{ LANG }}wiktionary-latest-pages-articles.xml

# Grab fresh Wiktionary dumps for all supported languages
[group('data')]
grab_fresh_dumps: (grab_dump "fr") (grab_dump "br")

## LinguaLibre data
# NOTE: There doesn't appear to be a much better way to do this than via PetScan + WikiGet,
#       c.f., https://commons.wikimedia.org/wiki/Help:Lingua_Libre/Download_datasets

# NOTE: Beware, LL uses ISO 639-3, so prefer passing a Set 3 code here!
# Grab a fresh list of Lingua Libre recordings for a given language (ISO 639-3)
[arg('LANG', pattern='[[:lower:]]{2,3}')]
[cache(outputs=f"data/external/{{ LANG }}-ll-filenames.txt")]
[group('data')]
[script]
grab_ll_filenames LANG: data_dirs
	set -euo pipefail
	echo "Grabbing latest {{ LANG }} Lingua Libre recording filenames..."
	wget "https://petscan.toolforge.org/?ores_prob_from=&edits%5Banons%5D=both&sitelinks_no=&language=commons&min_statements=&smaller=&edits%5Bbots%5D=both&cb_labels_yes_l=1&max_identifiers=&edits%5Bflagged%5D=both&templates_no=&min_sitelink_count=&categories=Lingua+Libre+pronunciation-{{ LANG }}&pagepile=&ns%5B6%5D=1&manual_list=&depth=0&max_sitelink_count=&maxlinks=&outlinks_yes=&interface_language=en&max_age=&ores_prediction=any&source_combination=&wpiu=any&file_media_types=&ns%5B0%5D=1&show_soft_redirects=both&cb_labels_no_l=1&talk_page_exists=both&links_to_all=&created_by=&referrer_name=&larger=&templates_yes=&page_image=any&since_rev0=&sortorder=ascending&output_compatability=catscan&search_filter=&max_statements=&project=wikimedia&search_max_results=500&cb_labels_any_l=1&rxp_filter=&format=plain&doit=" -O "data/external/{{ LANG }}-ll-filenames.txt"
	# NOTE: There is a known 404 for *one* file in the FRA list, so remove it.
	#       https://commons.wikimedia.org/wiki/File:LL-Q150_(fra)-Plutonora-treuilles.wav
	sed -e '/LL-Q150 (fra)-Plutonora-treuilles.wav/d' -i "data/external/{{ LANG }}-ll-filenames.txt"

# Grab fresh Lingua Libre recordings lists for all supported languages
[group('data')]
grab_fresh_ll_lists: (grab_ll_filenames "fra") (grab_ll_filenames "bre")

# NOTE: c.f., https://www.mediawiki.org/wiki/Wikimedia_APIs/Rate_limits
# Grab LL recordings for a given language (ISO 639-3)
[arg('LANG', pattern='[[:lower:]]{2,3}')]
[group('data')]
[script]
grab_ll_recordings LANG: data_dirs
	set -euo pipefail
	echo "Grabbing {{ LANG }} Lingua Libre recordings..."
	truncate -s 0 "reports/{{ LANG }}-wikiget.log"
	uv run --python={{ PYTHON_VERSION }} wikiget -b -l "reports/{{ LANG }}-wikiget.log" -o "data/raw/{{ LANG }}" "data/external/{{ LANG }}-ll-filenames.txt"

# Grab the Lingua Libre audio files as listed by grab_fresh_ll_lists
[group('data')]
grab_ll_audio: (grab_ll_recordings "fra") (grab_ll_recordings "bre")

# Query speaker information for the local LL recordings
[group('data')]
query_speaker_info: data_dirs
	uv run --python={{ PYTHON_VERSION }} wikiphonescrape speakers --logging --debug

## WikiData data
# Install wikibase-cli (requires NPM)
[group('data')]
wd:
	npm install --prefix . wikibase-cli

# Resolve place entities through wikidata queries
[group('data')]
[script]
resolve_place_ids: data_dirs wd
	set -euo pipefail

	echo "Collecting and resolving all relevant Wikidata entities..."
	# Collect all the entity IDs we care about
	jq .place_id data/interim/speaker_db.jsonl | \
	# Drop NULLs
	grep -v null | \
	# Dedupe
	uniq | \
	# Unquoted
	tr -d '"' | \
	# Looks like an actual Wikidata entity ID
	grep "^Q" | \
	# Space-separated values
	tr "\n" " " | \
	# Query everything in a single batch via wikibase-cli
	./node_modules/.bin/wd data --props labels --simplify | \
	# Reformat it in a simple id: label format
	# (in English, or whatever comes first)
	jq -c '{ (.id): .labels.en // first(.labels[]) }' \
	> data/interim/places_db.jsonl

	# Merge that back into our speaker DB
	uv run --python={{ PYTHON_VERSION }} wikiphonescrape resolve-speaker-ents

### Processing passes
# Run the Wiktionnary extraction pass *quietly* in the recommended production settings for a given language (ISO 639-1)
[arg('LANG', pattern='[[:lower:]]{2,3}')]
[default]
[group('project')]
extract LANG:
	@echo "Quietly running the parser for {{ LANG }} with wikitextparser and heuristic filtering"
	uv run --env-file quiet.env --python={{ PYTHON_VERSION }} wikiphonescrape wiki {{ LANG }} --logging --debug

# Run the extraction pass w/ debug logging in all the possible setting combinations for a given language (ISO 639-1)
[arg('LANG', pattern='[[:lower:]]{2,3}')]
[group('maintain')]
run LANG:
	@echo "Running the parser for {{ LANG }} with wikitextparser and heuristic filtering"
	uv run --python={{ PYTHON_VERSION }} wikiphonescrape wiki {{ LANG }} --logging --debug

	@echo "Running the parser for {{ LANG }} with wikitextparser and NO heuristic filtering"
	uv run --python={{ PYTHON_VERSION }} wikiphonescrape wiki {{ LANG }} --logging --debug --no-heuristics

# Extract transcriptions from local dumps for all supported languages
[group('project')]
extract_all: (extract "fr") (extract "br")

# Build the final dataset, by merging local LL recordings data for a given language (ISO 639-3) and speaker info into a previous extraction
[arg('LANG', pattern='[[:lower:]]{2,3}')]
[group('project')]
merge_ll_recordings LANG: data_dirs
	@echo "Merging {{ LANG }} local recordings into final dataset"
	uv run --env-file quiet.env --python={{ PYTHON_VERSION }} wikiphonescrape merge-recordings {{ LANG }} --logging --debug

# Merge local LL recordings for all supported languages
[group('project')]
merge_recordings: (merge_ll_recordings "fra") (merge_ll_recordings "bre")

# Export final dataset for a given language (ISO 639-3) to parquet
[arg('LANG', pattern='[[:lower:]]{2,3}')]
[group('project')]
dataset LANG:
	uv run --env-file quiet.env --python={{ PYTHON_VERSION }} wikiphonescrape export {{ LANG }} --logging --debug

# Export final dataset for all supported languages
[group('project')]
export_all: (dataset "fra") (dataset "bre")

# Run the full pipeline, from scratch, for a given language (ISO 639-3)
[arg('LANG', pattern='[[:lower:]]{2,3}')]
[group('project')]
[script(".venv/bin/python")]
pipeline LANG:
	# NOTE: grab_dump expects an ISO 639 Set 1 code,
	#       while grab_ll_filenames expects a Set 3 one,
	#       so do this in Python instead of a simple dependency chain :/.
	from subprocess import check_call

	from iso639 import Language, LanguageNotFoundError

	try:
		language = Language.match("{{ LANG }}")
	except LanguageNotFoundError as e:
		raise

	print(f"Running the full pipeline for {language.name} ({language.part3}) [{language.part1}]")
	# Not every language has a Set 1 code...
	lang_p1 = language.part1 or language.part3

	check_call(f"just grab_dump {lang_p1}", shell=True)
	check_call(f"just grab_ll_filenames {language.part3}", shell=True)
	check_call(f"just extract {lang_p1}", shell=True)
	check_call(f"just grab_ll_recordings {language.part3}", shell=True)
	# NOTE: Ideally, you'd process all the required languages *before* grabbing speaker info,
	#       as it operates over *all* languages.
	#       We just wanted to demonstrate the pipeline ordering here.
	check_call("just query_speaker_info", shell=True)
	check_call("just resolve_place_ids", shell=True)
	check_call(f"just merge_ll_recordings {language.part3}", shell=True)
	check_call(f"just dataset {language.part3}", shell=True)

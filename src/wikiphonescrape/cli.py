#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""Console script for wikiphonescrape."""

from typing import Annotated, Literal

from iso639 import Language, LanguageNotFoundError
from loguru import logger
import regex
import typer

from wikiphonescrape.config import REPORTS_DIR, console
from wikiphonescrape.dataset import export_to_polars
from wikiphonescrape.extraction import ExtractionContext
from wikiphonescrape.speakers import EntsResolution, Merge, SpeakerDB

app = typer.Typer(pretty_exceptions_show_locals=True)


def lang_cb(ctx: typer.Context, value: str):
	if ctx.resilient_parsing:
		return

	if not regex.fullmatch("[a-zA-Z]{2,3}", value):
		raise typer.BadParameter("Invalid ISO 639 language code")

	return value


@app.command()
def wiki(
	lang: Annotated[
		str, typer.Argument(help="ISO 639 language code of the Wiktionary dump to process", callback=lang_cb)
	] = "fr",
	parser: Annotated[
		Literal["mwph", "wtp"],
		typer.Option(
			help="Wikicode parser backend (mwparserfromhell or wikitextparser)", rich_help_panel="Parsing tweaks"
		),
	] = "mwph",
	disable_heuristics: Annotated[
		bool,
		typer.Option(
			"--no-heuristics",
			help="Disable heuristic filtering of dubious transcriptions",
			rich_help_panel="Parsing tweaks",
		),
	] = False,
	logging: Annotated[
		bool, typer.Option("--logging", help="Log to a file in addition to the console", rich_help_panel="Logging config")
	] = False,
	debug: Annotated[
		bool,
		typer.Option(
			"--debug",
			help="Enable verbose debug logging (file only, use LOGURU_LEVEL=DEBUG for the console)",
			rich_help_panel="Logging config",
		),
	] = False,
) -> None:
	"""Extract transcriptions from local Wiktionary dumps"""

	# Automagically handle the various ISO 639 formats...
	try:
		language = Language.match(lang)
	except LanguageNotFoundError as e:
		raise typer.BadParameter(str(e)) from e

	# Wiktionary prefers Part 1 codes
	lang = language.part1 or language.part3

	if logging:
		logfile = REPORTS_DIR / f"{lang}_{parser}{'' if disable_heuristics else '_heuristics'}.log"
		# Make sure we get a fresh log every run
		logfile.unlink(missing_ok=True)
		# NOTE: We're not async ourselves, but switching to enqeue *does* make log calls non-blocking.
		#       With our loguru patch switching the queue implementation, this makes us *slightly* (2h vs. 2h30) faster,
		#       (in ideal conditions: Py 3.15, fast single-core CPU, data in RAM via tmpfs).
		#       Extremely sensitive to the host environment, though, as I've seen it go slower on other machines
		#       with less ideal conditions (Py 3.14, highly threaded but low boost Xeon, data on HDD)...
		logger.add(logfile, level="DEBUG" if debug else "INFO", enqueue=True)
		console.print(f"{'[orange]Debug[/orange] logging' if debug else 'Logging'} to [magenta]{logfile}[/magenta]")

	ctx = ExtractionContext(lang, parser, not disable_heuristics)
	ctx.walk()


@app.command()
def speakers(
	logging: Annotated[
		bool, typer.Option("--logging", help="Log to a file in addition to the console", rich_help_panel="Logging config")
	] = False,
	debug: Annotated[
		bool,
		typer.Option(
			"--debug",
			help="Enable verbose debug logging (file only, use LOGURU_LEVEL=DEBUG for the console)",
			rich_help_panel="Logging config",
		),
	] = False,
) -> None:
	"""Build the speaker database for local LinguaLibre recordings"""

	if logging:
		logfile = REPORTS_DIR / "speaker_db.log"
		logfile.unlink(missing_ok=True)
		logger.add(logfile, level="DEBUG" if debug else "INFO", enqueue=True)
		console.print(f"{'[orange]Debug[/orange] logging' if debug else 'Logging'} to [magenta]{logfile}[/magenta]")

	ctx = SpeakerDB()
	ctx.build_speaker_db()


@app.command()
def resolve_speaker_ents(
	logging: Annotated[
		bool, typer.Option("--logging", help="Log to a file in addition to the console", rich_help_panel="Logging config")
	] = False,
	debug: Annotated[
		bool,
		typer.Option(
			"--debug",
			help="Enable verbose debug logging (file only, use LOGURU_LEVEL=DEBUG for the console)",
			rich_help_panel="Logging config",
		),
	] = False,
) -> None:
	"""Resolve Wikidata entities in the local speaker database"""

	if logging:
		logfile = REPORTS_DIR / "speaker_db.log"
		logfile.unlink(missing_ok=True)
		logger.add(logfile, level="DEBUG" if debug else "INFO", enqueue=True)
		console.print(f"{'[orange]Debug[/orange] logging' if debug else 'Logging'} to [magenta]{logfile}[/magenta]")

	ctx = EntsResolution()
	ctx.resolve()


@app.command()
def merge_recordings(
	lang: Annotated[
		str, typer.Argument(help="ISO 639 language code of the Wiktionary dump to enrich", callback=lang_cb)
	] = "fra",
	logging: Annotated[
		bool, typer.Option("--logging", help="Log to a file in addition to the console", rich_help_panel="Logging config")
	] = False,
	debug: Annotated[
		bool,
		typer.Option(
			"--debug",
			help="Enable verbose debug logging (file only, use LOGURU_LEVEL=DEBUG for the console)",
			rich_help_panel="Logging config",
		),
	] = False,
) -> None:
	"""Merge new local recordings into an existing Wiktionary extraction"""

	# Automagically handle the various ISO 639 formats...
	try:
		language = Language.match(lang)
	except LanguageNotFoundError as e:
		raise typer.BadParameter(str(e)) from e

	if logging:
		logfile = REPORTS_DIR / f"{language.part3}_merge.log"
		logfile.unlink(missing_ok=True)
		logger.add(logfile, level="DEBUG" if debug else "INFO", enqueue=True)
		console.print(f"{'[orange]Debug[/orange] logging' if debug else 'Logging'} to [magenta]{logfile}[/magenta]")

	ctx = Merge(language)
	ctx.merge()


@app.command()
def export(
	lang: Annotated[
		str, typer.Argument(help="ISO 639 language code of the final dataset to export", callback=lang_cb)
	] = "fra",
	logging: Annotated[
		bool, typer.Option("--logging", help="Log to a file in addition to the console", rich_help_panel="Logging config")
	] = False,
	debug: Annotated[
		bool,
		typer.Option(
			"--debug",
			help="Enable verbose debug logging (file only, use LOGURU_LEVEL=DEBUG for the console)",
			rich_help_panel="Logging config",
		),
	] = False,
) -> None:
	"""Export a fully processed dataset to parquet"""

	# Automagically handle the various ISO 639 formats...
	try:
		language = Language.match(lang)
	except LanguageNotFoundError as e:
		raise typer.BadParameter(str(e)) from e

	if logging:
		logfile = REPORTS_DIR / f"{language.part3}_export.log"
		logfile.unlink(missing_ok=True)
		logger.add(logfile, level="DEBUG" if debug else "INFO", enqueue=True)
		console.print(f"{'[orange]Debug[/orange] logging' if debug else 'Logging'} to [magenta]{logfile}[/magenta]")

	export_to_polars(language.part3)


if __name__ == "__main__":
	app()

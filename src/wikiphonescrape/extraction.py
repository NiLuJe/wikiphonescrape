# SPDX-License-Identifier: BSD-3-Clause
from collections.abc import Callable
import importlib
from pathlib import Path

import mwparserfromhell
from mwparserfromhell.nodes import Template as MWPHTemplate
from mwparserfromhell.wikicode import Wikicode as MWPHSection
import mwxml
from orderedsets import OrderedSet
import orjson
from rich.progress import (
	BarColumn,
	DownloadColumn,
	Progress,
	SpinnerColumn,
	TaskProgressColumn,
	TextColumn,
	TimeElapsedColumn,
	TimeRemainingColumn,
)
import wcwidth
import wikitextparser as wtp
from wikitextparser import Section as WTPSection
from wikitextparser import Template as WTPTemplate

from .config import INTERIM_DATA_DIR, console, logger, plain_logger
from .types import EntryMap, EntryMappings, LLAudioRecording, WiktionaryEntry
from .utils import RE_IPA, expand_variants, json_ser, mwph_value, not_ipa, sanitize_ipa, wtp_value

# Automagic URL for LinguaLibre audio recordings hosted on Commons
# WIKICOMMONS_LL_URL = "https://commons.wikimedia.org/wiki/Special:FilePath/"


class ExtractionContext:
	def __init__(self, lang: str, parser: str, heuristics: bool) -> None:
		self.lang = lang
		self.parser = parser
		self.enable_heuristics = heuristics

		try:
			pkg_name = __spec__.parent if __spec__ else "wikiphonescrape"
			lang_mod = importlib.import_module(f".lang.{self.lang}", package=pkg_name)
		except ModuleNotFoundError as e:
			logger.error(t"Sorry, lang <blue>{self.lang}</blue> is not supported!")
			raise NotImplementedError("Unsupported language") from e

		self.input_file: Path = lang_mod.WIKI_DUMP
		self.output_file = (
			INTERIM_DATA_DIR / f"{self.lang}_{self.parser}{'_heuristics' if self.enable_heuristics else ''}.jsonl"
		)

		if not self.input_file.exists():
			logger.error(t"Missing <blue>{self.lang}</blue> Wiktionary dump!")
			logger.info(t"Don't forget to run <green>just _grab_dump '{self.lang}'</green> to grab a fresh copy")
			raise FileNotFoundError("No Wiktionary dump found")

		self.broad_templates: frozenset[str] = lang_mod.BROAD_TRANSCRIPTION_TPL
		self.narrow_templates: frozenset[str] = lang_mod.NARROW_TRANSCRIPTION_TPL
		self.usual_templates: frozenset[str] = lang_mod.USUAL_TRANSCRIPTION_TPL
		self.audio_templates: frozenset[str] = lang_mod.AUDIO_TRANSCRIPTION_TPL
		self.weird_templates: frozenset[str] = lang_mod.DEPRECATED_TRANSCRIPTION_TPL
		self.relevant_templates: frozenset[str] = (
			self.broad_templates
			| self.narrow_templates
			| self.usual_templates
			| self.audio_templates
			| self.weird_templates
		)
		self.wikitext_preprocess: Callable[[str], str] | None = lang_mod.wikitext_preprocess
		self.mwph_parse_audio_template: Callable[[MWPHTemplate], LLAudioRecording] = lang_mod.mwph_parse_audio_template
		self.wtp_parse_audio_template: Callable[[WTPTemplate], LLAudioRecording] = lang_mod.wtp_parse_audio_template
		self.audio_section_name = lang_mod.AUDIO_SECTION_NAME
		self.mwph_parse_audio_section: Callable[[MWPHSection], list[LLAudioRecording]] = lang_mod.mwph_parse_audio_section
		self.wtp_parse_audio_section: Callable[[WTPSection], list[LLAudioRecording]] = lang_mod.wtp_parse_audio_section
		# Slight indirection so this can stay falsy when we have no relevant sections...
		self.relevant_sections: frozenset[str] = frozenset({section for section in [self.audio_section_name] if section})

		# NOTE: Assume stray apostrophes are primary stresses if the language doesn't feature ejectives
		#       (if it doesn't, we currently leave stray invalid apostrophes unresolved).
		if not lang_mod.HAS_EJECTIVES:
			from .utils import IPA_SUBSTITUTIONS

			IPA_SUBSTITUTIONS = IPA_SUBSTITUTIONS.update(str.maketrans({"'": "ˈ", "’": "ˈ"}))

	def mwph_extract(self, text: str, entry: WiktionaryEntry, ipa_fields: EntryMappings) -> None:
		wikicode = mwparserfromhell.parse(text)

		for template in wikicode.filter_templates():
			# NOTE: the matches method does a bunch of extra stuff we don't really need,
			#       and makes generalizing this harder anyway...
			tpl_name = str(template.name)
			if tpl_name not in self.relevant_templates:
				continue

			plain_logger.debug(t"{(' | '.join([f'{param.name}={param.value}' for param in template.params]))}")

			for e in ipa_fields:
				if tpl_name not in e.template:
					continue

				logger.debug(t"<red>{tpl_name}</red> -> <green>{e.name.title()}</green>")
				# Last param is the language code
				if mwph_value(template.params[-1]) != self.lang:
					plain_logger.debug(t"Skipping {e.name} transcription not in the target language!")
					continue

				# May contain multiple variants, keep all of them.
				# Also deal with wonky parameter ordering by ignoring empty values (e.g., fauteuil).
				e.field.update(ipa for param in template.params[:-1] if (ipa := sanitize_ipa(mwph_value(param))))
			if tpl_name in self.weird_templates:
				logger.log("NOTICE", t"<red>{tpl_name}</red> -> <green>weird</green> template!")
			elif tpl_name in self.audio_templates:
				logger.debug(t"<red>{tpl_name}</red> -> <green>Audio</green>")
				# NOTE: lang is a mandatory parameter... but not necessarily by name -_-"
				lang = mwph_value(template.get("lang")) if template.has("lang") else mwph_value(template.get("3"))
				if lang != self.lang:
					plain_logger.debug("Skipping audio recording not in the target language!")
					continue

				# Because for some reason the audio param is not mandatory...
				if not template.has("audio"):
					plain_logger.debug("Skipping audio with no file!")
					continue

				# NOTE: The implementation lives in each language module, as it's slightly less clunky this way,
				#       as the template layouts are not necessarily portable across languages...
				entry.audio.add(self.mwph_parse_audio_template(template))

		if not self.relevant_sections:
			# If we don't need to parse by section, return early
			return

		# Trim the fat by relying on matches here, hopefully that won't backfire...
		for section in wikicode.get_sections(
			flat=True, include_headings=True, matches=rf"({'|'.join(self.relevant_sections)})"
		):
			# Then check the heading for a specific type of relevant section
			if self.audio_section_name in str(section.get(0)):
				entry.audio.update(self.mwph_parse_audio_section(section))

	def wtp_extract(self, text: str, entry: WiktionaryEntry, ipa_fields: EntryMappings) -> None:
		parsed = wtp.parse(text)

		for template in parsed.templates:
			tpl_name = template.name
			if tpl_name not in self.relevant_templates:
				continue

			plain_logger.debug(t"{(' | '.join([f'{arg.name}={arg.value}' for arg in template.arguments]))}")

			for e in ipa_fields:
				if tpl_name not in e.template:
					continue

				logger.debug(t"<red>{tpl_name}</red> -> <green>{e.name.title()}</green>")
				# Last param is the language code
				if wtp_value(template.arguments[-1]) != self.lang:
					plain_logger.debug(t"Skipping {e.name} transcription not in the target language!")
					continue

				# May contain multiple variants, keep all of them.
				# Also deal with wonky parameter ordering by ignoring empty values (e.g., fauteuil).
				# NOTE: Unlike mwph, wtp doesn't implement __eq__ for Argument, so we poke at the field directly.
				e.field.update(ipa for arg in template.arguments[:-1] if (ipa := sanitize_ipa(wtp_value(arg))))
			if tpl_name in self.weird_templates:
				logger.log("NOTICE", t"<red>{tpl_name}</red> -> <green>weird</green> template!")
			elif tpl_name in self.audio_templates:
				logger.debug(t"<red>{tpl_name}</red> -> <green>Audio</green>")
				# NOTE: lang is a mandatory parameter... but not necessarily by name -_-"
				lang = template.get_arg("lang") or template.get_arg("3")
				lang = wtp_value(lang) if lang else None
				if lang != self.lang:
					plain_logger.debug("Skipping audio recording not in the target language!")
					continue

				# Because for some reason the audio param is not mandatory...
				if not template.has_arg("audio"):
					plain_logger.debug("Skipping audio with no file!")
					continue

				# NOTE: The implementation lives in each language module, as it's slightly less clunky this way,
				#       as the template layouts are not necessarily portable across languages...
				entry.audio.add(self.wtp_parse_audio_template(template))

		if not self.relevant_sections:
			# If we don't need to parse by section, return early
			return

		for section in parsed.sections:
			# NOTE: title can be None, which would break our tests below
			sec_title = section.title and section.title.strip() or "N/A"
			if sec_title not in self.relevant_sections:
				continue

			if sec_title in self.audio_section_name:
				entry.audio.update(self.wtp_parse_audio_section(section))

	def heuristics(self, entry: WiktionaryEntry, ipa_fields: EntryMappings) -> None:
		for e in ipa_fields:
			# Some pages also tag the differing phonemes between variants... (e.g., lundi @ FR)
			# Crappy heuristics ahead:
			#   if any of the available transcriptions in a given page contain multiple glyphs,
			#   exclude transcriptions that only contains a single glyph,
			#   except when the headword itself is only comprised of a single glyph.
			widths = {wcwidth.width(ipa, control_codes="ignore") for ipa in e.field}
			if (
				wcwidth.width(entry.title) > 1
				and any(width > 1 for width in widths)
				and any(width == 1 for width in widths)
			):
				logger.log(
					"NOTICE",
					t"Filtering out single phonemes from the extracted <green>{e.name}</green> transcriptions...",
				)
				# NOTE: We can't break the reference by simply using an assignment here,
				#       so do this with a *very* roundabout copy + clear + update...
				transcriptions = e.field.copy()
				e.field.clear()
				e.field.update(ipa for ipa in transcriptions if wcwidth.width(ipa) > 1)

				# Log what was removed for diagnostics
				plain_logger.debug(t"Dropped items: {' | '.join(transcriptions - e.field)}")

			# In the same vein, some pages do the same when tagging dropped syllables (e.g., homme @ FR),
			# so drop transcriptions that start with a dash...
			if any(ipa.startswith("-") for ipa in e.field):
				logger.log(
					"NOTICE",
					t"Filtering out incomplete transcriptions from the extracted <green>{e.name}</green> transcriptions...",
				)
				transcriptions = e.field.copy()
				e.field.clear()
				e.field.update(ipa for ipa in transcriptions if not ipa.startswith("-"))

				plain_logger.debug(t"Dropped items: {' | '.join(transcriptions - e.field)}")

			# Some pages will also provide in-context transcriptions, with multiple words.
			# Drop those if the headword wasn't itself multi-word.
			if " " not in entry.title and any(" " in ipa for ipa in e.field):
				logger.log(
					"NOTICE",
					t"Filtering out multi-word transcriptions from the extracted <green>{e.name}</green> transcriptions...",
				)
				transcriptions = e.field.copy()
				e.field.clear()
				e.field.update(ipa for ipa in transcriptions if " " not in ipa)

				plain_logger.debug(t"Dropped items: {' | '.join(transcriptions - e.field)}")

			# If headword isn't a compound word or multiple words, and usual or broad transcribes linking, skip those,
			# as we don't want the extra noise from linking with other words (e.g., neuf)
			if (
				e.name != "narrow"
				and not (" " in entry.title or "-" in entry.title)
				and any("‿" in ipa for ipa in e.field)
			):
				logger.log(
					"NOTICE",
					t"Filtering out transcriptions w/ linking from the extracted <green>{e.name}</green> transcriptions...",
				)
				transcriptions = e.field.copy()
				e.field.clear()
				e.field.update(ipa for ipa in transcriptions if "‿" not in ipa)

				plain_logger.debug(t"Dropped items: {' | '.join(transcriptions - e.field)}")

			# If something looks like it contains an unexpanded Wikitext template, drop it.
			if any("{{" in ipa for ipa in e.field):
				logger.log(
					"NOTICE",
					t"Filtering out unexpanded Wikitext templates from the extracted <green>{e.name}</green> transcriptions...",
				)
				transcriptions = e.field.copy()
				e.field.clear()
				e.field.update(ipa for ipa in transcriptions if "{{" not in ipa)

				plain_logger.debug(t"Dropped items: {' | '.join(transcriptions - e.field)}")

			# Instead of exhaustively listing variants, some transcriptions just inline variant segments between parentheses.
			# Expand those, so we can safely reject stray parentheses as invalid later.
			if any("(" in ipa for ipa in e.field):
				logger.log(
					"NOTICE",
					t"Expanding transcription variants from the extracted <green>{e.name}</green> transcriptions...",
				)
				transcriptions = e.field.copy()
				e.field.clear()
				e.field.update(expand_variants(transcriptions, OrderedSet()))

				plain_logger.debug(t"Dropped items: {' | '.join(transcriptions - e.field)}")
				plain_logger.debug(t"Added items: {' | '.join(e.field - transcriptions)}")

			# And, finally, just drop anything that looks like it contains invalid codepoints for IPA...
			if any(not_ipa(ipa) for ipa in e.field):
				logger.log(
					"NOTICE", t"Filtering out invalid IPA from the extracted <green>{e.name}</green> transcriptions..."
				)
				transcriptions = e.field.copy()
				e.field.clear()

				# We want to keep track the details of what we exclude here, so we need a proper loop construct :/
				valid_ipa = OrderedSet()
				for ipa in transcriptions:
					if invalid_cps := not_ipa(ipa):
						plain_logger.debug(t"Dropped invalid transcription: {ipa}")

						for pos, char in invalid_cps.items():
							logger.debug(t"Invalid IPA <red>{char}</red> @ <green>{pos}</green>")

						# For now, do an extra pass to see if it would pass our insane regex, too...
						m = RE_IPA.search(ipa)
						if m:
							logger.debug(
								t"First invalid match (via RE): <red>{m.group()}</red> @ <green>{m.start()}</green><white>:</white><green>{m.end()}</green>"
							)

						continue

					valid_ipa.add(ipa)

				e.field.update(valid_ipa)

	def audio_heuristics(self, entry: WiktionaryEntry) -> None:
		# Also drop invalid IPA for audio transcriptions...
		if any((recording.ipa and not_ipa(recording.ipa)) for recording in entry.audio):
			logger.log("NOTICE", "Filtering out invalid IPA from the extracted <green>audio</green> transcriptions...")

			for recording in entry.audio:
				if not recording.ipa:
					continue

				if invalid_cps := not_ipa(recording.ipa):
					plain_logger.debug(t"Dropped invalid transcription: {recording.ipa}")

					for pos, char in invalid_cps.items():
						logger.debug(t"Invalid IPA <red>{char}</red> @ <green>{pos}</green>")

					# NOTE: Right now, we just drop the transcription.
					#       We might want to drop the whole recording instead?
					recording.ipa = None

	def walk(self) -> None:
		logger.info(
			t"Extracting data for lang <cyan>{self.lang}</cyan> via <yellow>{self.parser}</yellow> <red>{'with' if self.enable_heuristics else 'without'}</red> heuristic filtering"
		)

		with (
			Progress(
				SpinnerColumn(),
				TextColumn("[progress.description]{task.description}"),
				BarColumn(),
				TaskProgressColumn(),
				DownloadColumn(binary_units=True),
				TimeRemainingColumn(),
				TimeElapsedColumn(),
				console=console,
				refresh_per_second=5,
			) as progress,
			progress.open(
				self.input_file,
				"rb",
				description=f"Parsing… ({self.lang.upper()}|{self.parser}|{self.enable_heuristics and '+h' or '-h'})",
			) as fh,
			self.output_file.open("wb") as outfh,
		):
			self.dump = mwxml.Dump.from_file(fh)

			for page in self.dump:
				# Sanitize the title because of those pesky backslashes in FR Witkionary...
				title = page.title.replace("\\", "/")

				logger.info(t"Parsing <blue>{title}</blue>...")

				entry = WiktionaryEntry(title=title)

				# We only care about the top-level namespace
				if page.namespace != 0:
					plain_logger.log("NOTICE", "Unwanted namespace")
					continue

				# We only have one rev in these dumps
				rev = next(page)

				# Skip non-text pages
				if rev.format != "text/x-wiki":
					plain_logger.log("NOTICE", "Not a wikitext page")
					continue

				text = rev.text

				# Skip redirections
				if text.startswith("#REDIRECTION"):
					plain_logger.log("NOTICE", "Is a redirection")
					continue

				# Apply language-sepcific preprocessing, if any
				if self.wikitext_preprocess:
					text = self.wikitext_preprocess(text)

				# Map templates to entry fields (beware of breaking the reference to the entry field!)
				ipa_fields = [
					EntryMap("broad", self.broad_templates, entry.broad_ipa),
					EntryMap("narrow", self.narrow_templates, entry.narrow_ipa),
					EntryMap("usual", self.usual_templates, entry.usual_ipa),
				]
				# NOTE: No catchall, this will be guarded via typer choices
				match self.parser:
					case "mwph":
						self.mwph_extract(text, entry, ipa_fields)
					case "wtp":
						self.wtp_extract(text, entry, ipa_fields)
				# Run the common filtering pass, if requested
				if self.enable_heuristics:
					self.heuristics(entry, ipa_fields)
					self.audio_heuristics(entry)

				# Skip the entry if we don't have at least a single transcription!
				if all(not getattr(entry, transcription) for transcription in ["broad_ipa", "narrow_ipa", "usual_ipa"]):
					plain_logger.log("NOTICE", "No valid transcriptions")
					continue

				outfh.write(orjson.dumps(entry, default=json_ser, option=orjson.OPT_APPEND_NEWLINE))

		logger.success(t"Done! Extracted data written to <magenta>{self.output_file}</magenta>")

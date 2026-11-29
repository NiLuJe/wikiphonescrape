# SPDX-License-Identifier: BSD-3-Clause
from enum import StrEnum, auto

from mwparserfromhell.nodes import Template as MWPHTemplate
from mwparserfromhell.nodes.extras import Parameter as MWPHParameter
from mwparserfromhell.wikicode import Wikicode as MWPHSection
from orderedsets import OrderedSet
import regex
import wikitextparser as wtp
from wikitextparser import Argument as WTPArgument
from wikitextparser import Section as WTPSection
from wikitextparser import Template as WTPTemplate
from wikitextparser import WikiList as WTPWikiList
from wikitextparser import remove_markup

from ..config import EXTERNAL_DATA_DIR, logger, plain_logger
from ..types import LLAudioRecording
from ..utils import mwph_value, sanitize_ipa, wtp_value

LANG = __name__.split(".")[-1]
# Used at runtime to detect whether stray apostrophes can be safely assumed to be primary stresses, and not ejectives
HAS_EJECTIVES = False

WIKI_DUMP = EXTERNAL_DATA_DIR / f"{LANG}wiktionary-latest-pages-articles.xml"
# TODO: Deal with https://br.wiktionary.org/wiki/Patrom:br-taol-GhaB?

# c.f., https://br.wiktionary.org/wiki/Stagadenn:Distagadur
BROAD_TRANSCRIPTION_TPL = frozenset(
	{
		"dist",
	}
)
NARROW_TRANSCRIPTION_TPL = frozenset({})
USUAL_TRANSCRIPTION_TPL = frozenset({})
AUDIO_TRANSCRIPTION_TPL = frozenset({})
# There's no dedicated template for audio, so, we'll rely on the section name instead...
AUDIO_SECTION_NAME = "dist"


class SpeakerFluency(StrEnum):
	BEGINNER = "N/A"
	AVERAGE = "N/A"
	GOOD = "N/A"
	NATIVE = "N/A"
	UNKNOWN = auto()


AUDIO_IPA_PARAM = "N/A"
AUDIO_UTTERANCE_PARAM = "N/A"
AUDIO_LEVEL_PARAM = "N/A"
AUDIO_FILE_PARAM = "N/A"

# We'll need to manually expand section-generating templates to help us navigate said sections.
# Thankfully, they tend to follow a simple pattern: being bracketed by dashes,
# so we'll regex that into submission...
RE_SECTION = regex.compile(r"{{-([[:alpha:]]+)-}}")


def wikitext_preprocess(text: str) -> str:
	return RE_SECTION.sub(r"== \1 == ", text)


# Small helper to translate fluencies
def mwph_fluency(param: MWPHParameter) -> str:
	# i.e., convert to localized enum, then return the enum's member name instead of the localized version
	return SpeakerFluency(mwph_value(param)).name.lower()


def mwph_parse_audio_template(template: MWPHTemplate) -> LLAudioRecording:
	raise RuntimeError("This language doesn't parse audio by template")


def mwph_parse_audio_section(section: MWPHSection) -> OrderedSet[LLAudioRecording]:
	raise NotImplementedError("TODO")


def wtp_fluency(arg: WTPArgument) -> str:
	# i.e., convert to localized enum, then return the enum's member name instead of the localized version
	return SpeakerFluency(wtp_value(arg)).name.lower()


def wtp_parse_audio_template(template: WTPTemplate) -> LLAudioRecording:
	raise RuntimeError("This language doesn't parse audio by template")


AUDIO_WIDGET_PREFIX = "Restr:"
RE_UTTERANCE = regex.compile(r'"(.+)"')
RE_MULTILINE_ITEM = regex.compile(r'"\s+')


def wtp_parse_audio_section(section: WTPSection) -> OrderedSet[LLAudioRecording]:
	results = OrderedSet()

	# Mangle sections spread across two lines back into shape.
	# NOTE: We have to build a new section,
	#       as the contents setter doesn't "take" for get_lists :/.
	section = WTPSection(RE_MULTILINE_ITEM.sub('" ', section.contents))
	plain_logger.debug(section.contents)

	# NOTE: These *should* be single-depth lists,
	#       but let's flatten these via a pattern trick, just in case...
	section_items = section.get_lists(pattern=r"\*+")
	# ...But we may also find a single item, outside of a list,
	# so, just wrap the whole section in a list of WikiList ourselves,
	# to match the get_lists signature and keep the rest of the code simpler...
	if not section_items:
		section_items = [WTPWikiList(section.contents.strip(), pattern="")]

	for items in section_items:
		for item in items.items:
			plain_logger.debug(t"Section item: {item}")
			recording = LLAudioRecording()

			# A common pattern should be:
			# {loc (optionaly as a link to BR wikipedia)}: "headword {dist template}" {audio widget}
			parsed_item = wtp.parse(item)

			for link in parsed_item.wikilinks:
				if link.text and link.text != "frameless":
					# The audio widget doesn't have a text, so this should always be the location
					recording.loc = link.text.strip()
				if link.title:
					if link.title.startswith(AUDIO_WIDGET_PREFIX):
						recording.file = link.title[len(AUDIO_WIDGET_PREFIX) :].strip()

			# Don't bother any further if we couldn't extract an audio file
			if not recording.file:
				continue

			# Don't bother any further if the recording doesn't come from Lingua Libre
			# (this also excludes a few mistagged foreign recordings, e.g., "aunt").
			if not recording.file.startswith("LL-Q"):
				logger.debug(t"Ignoring non-Lingua Libre recording: <yellow>{recording.file}</yellow>")
				continue

			# If the loc wasn't in a link, it's in plaintext
			if not recording.loc and ":" in item:
				recording.loc = item[: item.index(":")].strip()

			# Extract the transcription roughly like we do for the rest of the page
			for template in parsed_item.templates:
				tpl_name = template.name
				if tpl_name not in BROAD_TRANSCRIPTION_TPL:
					continue

				plain_logger.debug(t"{(' | '.join([f'{arg.name}={arg.value}' for arg in template.arguments]))}")
				logger.debug(t"<red>{tpl_name}</red> -> <green>broad (for audio)</green>")
				# Last param is the language code
				if wtp_value(template.arguments[-1]) != LANG:
					plain_logger.debug("Skipping broad transcription not in the target language!")
					continue

				# There should only be a single argument in there, so, keep the first one...
				for arg in template.arguments[:-1]:
					if ipa := sanitize_ipa(wtp_value(arg)):
						recording.ipa = ipa
						break

			# Don't bother any further if we don't have a transcription:
			# most of the recordings should come from Lingua Libre,
			# so we should *always* have that filled in.
			# (This also happens to filter out a few foreign recordings, e.g., krank).
			if not recording.ipa:
				continue

			# And, finally, the utterance should be in plaintext, and quoted.
			# As the quoted portion includes the transcription template,
			# strip all markup to make our job easier...
			plain_item = remove_markup(item)
			m = RE_UTTERANCE.search(plain_item)
			if m:
				recording.utterance = m.group(1).strip()

			results.add(recording)

	return results


DEPRECATED_TRANSCRIPTION_TPL = frozenset({})

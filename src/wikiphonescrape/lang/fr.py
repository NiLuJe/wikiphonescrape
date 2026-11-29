# SPDX-License-Identifier: BSD-3-Clause
from enum import StrEnum, auto

from mwparserfromhell.nodes import Template as MWPHTemplate
from mwparserfromhell.nodes.extras import Parameter as MWPHParameter
from mwparserfromhell.wikicode import Wikicode as MWPHSection
from orderedsets import OrderedSet
from wikitextparser import Argument as WTPArgument
from wikitextparser import Section as WTPSection
from wikitextparser import Template as WTPTemplate

from ..config import EXTERNAL_DATA_DIR
from ..types import LLAudioRecording
from ..utils import mwph_value, sanitize_ipa, wtp_safe_value, wtp_value

# FR: https://fr.wiktionary.org/wiki/Annexe:Prononciation/fran%C3%A7ais
LANG = __name__.split(".")[-1]
# Used at runtime to detect whether stray apostrophes can be safely assumed to be primary stresses, and not ejectives
HAS_EJECTIVES = False

WIKI_DUMP = EXTERNAL_DATA_DIR / f"{LANG}wiktionary-latest-pages-articles.xml"
# NOTE: Every form gets a dedicated entry, so we don't have to deal with this in any way here.
#       c.f., https://fr.wiktionary.org/wiki/Convention:Flexions
#           & https://fr.wiktionary.org/wiki/Convention:Conjugaisons

# c.f., https://fr.wiktionary.org/wiki/Convention:Prononciation_%C3%A9crite#M%C3%A9thode
# and   https://fr.wiktionary.org/wiki/Aide:Prononciation_%C3%A9crite
BROAD_TRANSCRIPTION_TPL = frozenset(
	{
		"phono",
	}
)
NARROW_TRANSCRIPTION_TPL = frozenset(
	{
		"phon",
	}
)
USUAL_TRANSCRIPTION_TPL = frozenset(
	{
		"pron",
	}
)

# c.f., https://fr.wiktionary.org/wiki/Convention:Prononciation_audio
AUDIO_TRANSCRIPTION_TPL = frozenset(
	{
		"écouter",
	}
)
# We prefer using the dedicated template here, so keep this empty
AUDIO_SECTION_NAME = ""


class SpeakerFluency(StrEnum):
	BEGINNER = "débutant"
	AVERAGE = "moyen"
	GOOD = "bon"
	NATIVE = ""
	UNKNOWN = auto()


AUDIO_IPA_PARAM = "pron"
AUDIO_UTTERANCE_PARAM = "titre"
AUDIO_LEVEL_PARAM = "niveau"
AUDIO_FILE_PARAM = "audio"

# We don't need any preprocessing for this language
wikitext_preprocess = None


# Small helper to translate fluencies
def mwph_fluency(param: MWPHParameter) -> str:
	# i.e., convert to localized enum, then return the enum's member name instead of the localized version
	return SpeakerFluency(mwph_value(param)).name.lower()


def mwph_parse_audio_template(template: MWPHTemplate) -> LLAudioRecording:
	ipa = (
		sanitize_ipa(mwph_value(template.get(AUDIO_IPA_PARAM)))
		if template.has(AUDIO_IPA_PARAM, ignore_empty=True)
		else sanitize_ipa(mwph_value(template.get("2")))
		if template.has("2", ignore_empty=True)
		else None
	)
	ipa = ipa or None

	return LLAudioRecording(
		loc=mwph_value(template.get("1")) if template.has("1") else None,
		ipa=ipa,
		level=mwph_fluency(template.get(AUDIO_LEVEL_PARAM))
		if template.has(AUDIO_LEVEL_PARAM)
		else mwph_fluency(template.get("4"))
		if template.has("4")
		else "native",
		utterance=mwph_value(template.get(AUDIO_UTTERANCE_PARAM)) if template.has(AUDIO_UTTERANCE_PARAM) else None,
		file=mwph_value(template.get(AUDIO_FILE_PARAM)),
	)


def mwph_parse_audio_section(section: MWPHSection) -> OrderedSet[LLAudioRecording]:
	raise RuntimeError("This language doesn't parse audio by section")


def wtp_fluency(arg: WTPArgument) -> str:
	# i.e., convert to localized enum, then return the enum's member name instead of the localized version
	return SpeakerFluency(wtp_value(arg)).name.lower()


def wtp_parse_audio_template(template: WTPTemplate) -> LLAudioRecording:
	loc = wtp_safe_value(template.get_arg("1"))

	# Ignore empty values
	ipa = wtp_safe_value(template.get_arg(AUDIO_IPA_PARAM)) or wtp_safe_value(template.get_arg("2"))
	ipa = sanitize_ipa(ipa) if ipa else None
	ipa = ipa or None

	level = template.get_arg(AUDIO_LEVEL_PARAM) or template.get_arg("4")
	level = wtp_fluency(level) if level else "native"

	utterance = wtp_safe_value(template.get_arg(AUDIO_UTTERANCE_PARAM))

	file = wtp_safe_value(template.get_arg(AUDIO_FILE_PARAM))

	return LLAudioRecording(
		loc=loc,
		ipa=ipa,
		level=level,
		utterance=utterance,
		file=file,
	)


def wtp_parse_audio_section(section: WTPSection) -> OrderedSet[LLAudioRecording]:
	raise RuntimeError("This language doesn't parse audio by section")


# c.f., https://github.com/tatuylonen/wiktextract/blob/ccec6f120efedd84f57fe0f1631e89408e9cb62a/src/wiktextract/extractor/fr/pronunciation.py#L52 for outliers...
DEPRECATED_TRANSCRIPTION_TPL = frozenset(
	{
		"prononciation",  # alias of pron? (Might be okay to pick up as pron)
		"//",  # alias of phono?
		# "pron-recons",
		# "prononciation reconstruite",
		# "pron recons",
		"pron-API",  # alias of pron? (Sometimes used for paronyms, which we definitely don't want; Also in refs, which we don't want)
		"API",  # cool. cool, cool, cool.
	}
)

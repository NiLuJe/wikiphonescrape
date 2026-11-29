# SPDX-License-Identifier: BSD-3-Clause
from collections.abc import Mapping
import unicodedata

from more_itertools import peekable
from mwparserfromhell.nodes.extras import Parameter as MWPHParameter
from orderedsets import OrderedSet
import regex
from SPARQLWrapper.SmartWrapper import Value
from wikitextparser import Argument as WTPArgument

from .ipa import PANPHON_SUBSTITUTIONS, Validator
from .types import InvalidIPACodepoints

# NOTE: Can't put / in here, as it's sometimes used to indicate possible phone variations,
#       and we'll either drop or handle those down the line...
#       Same idea for [ and ]
# NOTE: And in a similar vein, we can't strip dashes,
#       because they're detected in a filtering pass later...
# NOTE: ' is handled at runtime, depending on the language,
#         to resolve potential ambiguïty between ejectives and primary stresses...
IPA_SUBSTITUTIONS = str.maketrans(
	{
		" ": " ",  # nbsp
		" ": " ",  # ensp
		" ": " ",  # emsp
		" ": " ",  # emsp13
		" ": " ",  # emsp14
		" ": " ",  # U+2006
		" ": " ",  # numsp
		" ": " ",  # puncsp
		" ": " ",  # thinsp
		" ": " ",  # hairsp
		" ": " ",  # U+202F
		" ": " ",  # MediumSpace
		"\n": "",
		"\\": "",  # NOTE: Actually used in ExtIPA (reiteration)
		":": "ː",
		"g": "ɡ",
		"µ": "ɥ",  # micro
		"μ": "ɥ",  # mu
		"ε": "ɛ",  # epsilon
		"ǝ": "ə",  # turned e
		"ɚ": "ə˞",  # Not a real composition in the UCD; Rejected by panphon, but technically found in the inventory, c.f., https://www.internationalphoneticassociation.org/IPAcharts/common_files/pdfs/pdfs_IPA_charts_E/IPA_Kiel_sl.pdf
		"ɝ": "ɜ˞",  # Ditto
		# This one is specifically to match a non-IPA panphon convention, c.f.,
		# https://github.com/dmort27/panphon/blob/a49c242d3307864312a2701055faefa4e548501c/panphon/data/diacritic_definitions.yml#L124C13-L139
		# Although the latter is technically found in the inventory, under "additional symbols".
		"ˁ": "ˀ",  # IPA -> panphon
		# ",": "ˌ"  # Pretty big assumption :/
		# "ʳ": "ˠ", # Velarized? (Ditto w/ ʶ)
		# "ʳ": "˞",  # Rhoticity? (Ditto w/ ʶ)
		# "ʤ": "dʒ",  # Could also be the affricate d͡ʒ :/ (In fact, the digraph form is listed as the affricate in the inventory).
	}
)


# Despite the templates, some characters may be stored in their composed form;
# IPA should always be decomposed, so, ensure that's actually the case.
# It also happens to help our insane regex, which expects the decomposed form.
# NOTE: A *much stricter* approach would be to rely on panphon's segmentation,
#       but, besides being extremely strict, it also doesn't support tone and stress markers,
#       and, oh, well, spaces, either ;o).
def sanitize_ipa(ipa: str) -> str:
	return unicodedata.normalize("NFD", ipa.replace("'''", "").translate(IPA_SUBSTITUTIONS).lower()).strip()


RE_VARIANTS = regex.compile(r"\(.+?\)")


# NOTE: Insertion order is *roughly* preserved:
#       if there's a single variant in a given candidate, the variant without the parens content comes first;
#       if there's multiple variants in a given candidate, variants with the parens expanded come first.
#       But, most importantly, all the variants stay grouped at the same relative position as the *initial* candidate,
#       so we preserve the appearance order in the wiki page.
def expand_variants(ipa_candidates: OrderedSet[str], results: OrderedSet[str]) -> OrderedSet[str]:
	for ipa in ipa_candidates:
		# NOTE: A stock iterator is always truthy, so we go through more-itertool's peekable
		if matches := peekable(RE_VARIANTS.finditer(ipa)):
			for m in matches:
				variants = OrderedSet(
					[
						# Drop the whole match (i.e., the full parenthesized group)
						f"{m.string[: m.start()]}{m.string[m.end() :]}",
						# Include the *contents* of the parentheses, without the parentheses themselves
						f"{m.string[: m.start()]}{m.string[m.start() + 1 : m.end() - 1]}{m.string[m.end() :]}",
					]
				)

				expand_variants(variants, results)
		else:
			# Nothing to expand, pass it as-is
			results.add(ipa)

	return results


# Unfortunately, there isn't a dedicated Unicode character class for the whole IPA, instead,
# it's scattered across quite a few blocks, making a regex slightly unwiedly...
# c.f., https://en.wikipedia.org/wiki/Phonetic_symbols_in_Unicode#Unicode_blocks
# NOTE: This means that the warnings in https://www.unicode.org/reports/tr18/#Character_Blocks *very* much apply here:
#       this is an approximation at best, as the ranges we're using will include a *bunch* of extra crap,
#       this isn't a perfect exhaustive list of *just* IPA codepoints...
# NOTE: To add insult to injury, the rust regex crate doesn't support the Block propery,
#       so we'd have to use manual \x ranges in ripgrep and polars...
#       (The Python regex packages *does* support that via \p{Block=Block_Name}).
#       So a rg monstrosity wool loke something like that...
#       (with the spaces, quotes, dots, and parenthesis)
#       Sidebar: parenthesis are iffy to begin with, so we might want to just drop them...
# rg "[^\x{0061}-\x{007A}\x{0080}-\x{00FF}\x{0100}-\x{017F}\x{0180}-\x{024F}\x{0250}-\x{02AF}\x{02B0}-\x{02FF}\x{0300}-\x{036F}\x{0370}-\x{03FF}\x{1AB0}-\x{1AFF}\x{1DC0}-\x{1DFF}\x{2000}-\x{206F}\x{2070}-\x{209F}\x{2190}-\x{21FF}\x{2C60}-\x{2C7F}\x{A700}-\x{A71F}\x{1D00}-\x{1D7F}\x{1D80}-\x{1DBF}\x{A720}-\x{A7FF}\x{AB30}-\x{AB6F}\x{10780}-\x{107BF}\x{1DF00}-\x{1DFFF}\"\.() ]"
RE_IPA_PAT = (
	r"[^"  # Flag anything that isn't IPA (instead of requiring a perfect IPA full match); also makes it more usable in the rg usecase ;).
	r"a-z"  # i.e., a subset of Basic Latin, as we definitely don't need ASCII punctuation marks and capitals
	r" \."  # Allow spaces and syllable breaks
	r"\p{Block=Latin-1 Supplement}"
	r"\p{Block=Latin Extended-A}"
	r"\p{Block=Latin Extended-B}"
	r"\p{Block=IPA Extensions}"
	r"\p{Block=Spacing Modifier Letters}"
	r"\p{Block=Combining Diacritical Marks}"
	r"\p{Block=Greek and Coptic}"
	r"\p{Block=Combining Diacritical Marks Extended}"
	r"\p{Block=Combining Diacritical Marks Supplement}"
	r"\p{Block=General Punctuation}"
	r"\p{Block=Superscripts and Subscripts}"
	r"\p{Block=Arrows}"
	r"\p{Block=Latin Extended-C}"
	r"\p{Block=Modifier Tone Letters}"
	r"\p{Block=Phonetic Extensions}"
	r"\p{Block=Phonetic Extensions Supplement}"
	r"\p{Block=Latin Extended-D}"
	r"\p{Block=Latin Extended-E}"
	r"\p{Block=Latin Extended-F}"
	r"\p{Block=Latin Extended-G}"
	r"]"
)

RE_IPA = regex.compile(RE_IPA_PAT)


# Lenient RE implementation
def re_not_ipa(ipa: str) -> bool:
	return bool(RE_IPA.search(ipa))


# Rely on panphon, for a more exhaustive validation
IPA_VALIDATOR = Validator()


# Stricter, panphon implementation
def ph_not_ipa(ipa: str) -> bool:
	# NOTE: We already ensure NFD earlier, so skip normalization here
	return not IPA_VALIDATOR.ft.validate_word(ipa.translate(PANPHON_SUBSTITUTIONS), normalize=False)


# Also based on panphon, but with diagnostics
def not_ipa(ipa: str) -> InvalidIPACodepoints:
	return IPA_VALIDATOR.is_invalid(ipa)


# Because JSON is the worst
def json_ser(obj: object):
	if isinstance(obj, (OrderedSet, set)):
		return list(obj)
	raise TypeError


# Abstract out that boilerplate
def mwph_value(param: MWPHParameter) -> str:
	return str(param.value).strip()


def wtp_value(arg: WTPArgument) -> str:
	return arg.value.strip()


def wtp_safe_value(arg: WTPArgument | None) -> str | None:
	return wtp_value(arg) if arg else None


def sparql_safe_value(binding: Mapping[str, Value], key: str) -> str | None:
	item = binding.get(key)

	if item is None:
		return None

	return item.value


# The SIL database calls some languages sliiightly differently than LinguaLibre, correct that so we can match those properly...
# c.f., https://iso639-3.sil.org/code_tables/639/data
# NOTE: This is very much non-exhaustive, and only based on our current runs on fra & bre dumps!
LL_TO_SIL = {
	"Occitan": "Occitan (post 1500)",  # oci, as opposed to pro
	"Old Occitan": "Old Occitan (to 1500)",
	"Franco-Provençal": "Arpitan",
	"Alemannic German": "Alemannic",
	"Ancient Greek": "Ancient Greek (to 1453)",
	"Greek": "Modern Greek (1453-)",
	"Swahili": "Kiswahili",
	"Walser German": "Walser",
	"American English": "English",
	"British English": "English",
	"Fula": "Fulah",
	"Gascon": "Occitan (post 1500)",  # gsc was subsumed into oci
	"Lemosin dialect": "Occitan (post 1500)",  # lms was subsumed into oci
	"Cantonese": "Yue Chinese",
	"Dioula language": "Dyula",
	"Mauritian Creole": "Morisyen",
	"Shawiya language": "Tachawit",
	"Teochew": "Min Nan Chinese",  # pending a more granular code...
	"Luba-Kasai language": "Luba-Lulua",
	"Old French": "Old French (842-ca. 1400)",
	"Filipino language": "Filipino",
	"Māori": "Maori",
	"Malay": "Malay (macrolanguage)",  # not knowing any better, might be zlm or zsm?
	"Rapa Nui": "Rapanui",
	"Tokelauan": "Tokelau",
	"Slovene": "Slovenian",
	"Faka'uvea": "Wallisian",
}

# SPDX-License-Identifier: BSD-3-Clause
import panphon
import regex

from .types import InvalidIPACodepoints

# Let through a few Wiktionary idiosyncracies,
# as well as a few diacritics that panphon doesn't handle...
PANPHON_SUBSTITUTIONS = str.maketrans(
	{
		# Punctuation
		" ": "",
		".": "",  # Actually the proper symbol for a syllable break in IPA, and used extensively as such on FR ;).
		# And then stuff missing from panphon's data/diacritic_definitions.yml
		# Suprasegmentals
		"ˑ": "ː",  # half-long to long
		# Diacritics
		"̬": "",  # voiced
		"̹": "",  # more rounded
		"̜": "",  # less rounded
		"̚": "",  # no audible release
		# Tones and word accents
		"ˈ": "",  # prim
		"ˌ": "",  # sec
		"‿": "",  # linking
		"̆": "",  # xtra short
		"̋": "",  # xtra hi
		"́": "",  # hi
		"̄": "",  # mid
		"̀": "",  # lo
		"̏": "",  # xtra lo
		# Tie bars, as panphon handles affricates with a small catalog of known affricates
		# NOTE: Ignoring those altogether might be a *tad* generous.
		#       That said, the ZIPA paper did something similar; and so does the whipa metrics code.
		"͜": "",  # tie below
		"͡": "",  # tie above
	}
)


# This basically reimplements panphon.bin.validate_ipa,
# but based on the newer (and hopefully faster) trie implementation
# (from https://github.com/dmort27/panphon/pull/29).
# Also, with a slightly tweaked API that better fits our usage,
# as well as more diagnostics.
class Validator:
	def __init__(self) -> None:
		# Mangle our translation table into a character class
		ack_pat = f"[{regex.escape(''.join(map(chr, PANPHON_SUBSTITUTIONS.keys())))}]"
		self.ack_re = regex.compile(ack_pat, regex.V1 | regex.U)
		self.ft = panphon.FeatureTable()

	def is_invalid(self, word: str) -> InvalidIPACodepoints:
		invalid = {}

		# c.f., panphon.featuretable._segs
		pos = 0
		while word:
			seg_m = self.ft.longest_one_seg_prefix(word, False)
			ack_m = self.ack_re.match(word)
			if seg_m:
				length = len(seg_m)

				word = word[length:]
				pos += length
			elif ack_m:
				length = len(ack_m.group(0))

				word = word[length:]
				pos += length
			else:
				invalid[pos] = word[0]

				word = word[1:]
				pos += 1

		return invalid

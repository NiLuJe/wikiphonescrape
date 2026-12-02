# SPDX-License-Identifier: BSD-3-Clause
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum, auto
from typing import NamedTuple, Self

from orderedsets import OrderedSet

# Maps invalid IPA, pos: chr
type InvalidIPACodepoints = dict[int, str]


# NOTE: Appears to be a custom scale, not https://commons.wikimedia.org/wiki/Commons:Babel
class LanguageLevel(StrEnum):
	BEGINNER = "beginner"
	AVERAGE = "average"
	GOOD = "good"
	NATIVE = "native"
	UNKNOWN = auto()


# c.f., https://fr.wiktionary.org/wiki/Mod%C3%A8le:%C3%A9couter#Param%C3%A8tres
#       (This should *hopefully* be mostly portable to other languages...)
@dataclass
class LLAudioRecording:
	"""Class storing data from a single LinguaLibre recording"""

	loc: str | None = None
	ipa: str | None = None
	level: LanguageLevel | None = None
	utterance: str | None = None
	file: str | None = None

	def __hash__(self) -> int:
		return hash(self.file)

	@classmethod
	def from_dict(cls: type[Self], obj: Mapping) -> Self:
		"""Reshape after a JSON deser"""
		return cls(
			loc=obj["loc"],
			ipa=obj["ipa"],
			level=LanguageLevel(obj["level"]) if obj["level"] is not None else None,
			utterance=obj["utterance"],
			file=obj["file"],
		)


@dataclass
class WiktionaryEntry:
	"""Class storing data from a single Wiktionary page"""

	# NOTE: We keep transcriptions as an OrderedSet (which will devolve into a list in the JSON dump)
	#       to deduplicate entries while preserving insertion order,
	#       as variants tend to come later/last...
	#       (And also, ordering will keep the JSON dumps stable and reproductible).
	title: str
	broad_ipa: OrderedSet[str] = field(default_factory=OrderedSet)
	narrow_ipa: OrderedSet[str] = field(default_factory=OrderedSet)
	usual_ipa: OrderedSet[str] = field(default_factory=OrderedSet)
	audio: OrderedSet[LLAudioRecording] = field(default_factory=OrderedSet)

	@classmethod
	def from_dict(cls: type[Self], obj: Mapping) -> Self:
		"""Reshape after a JSON deser"""
		return cls(
			title=obj["title"],
			broad_ipa=OrderedSet(obj["broad_ipa"]),
			narrow_ipa=OrderedSet(obj["narrow_ipa"]),
			usual_ipa=OrderedSet(obj["usual_ipa"]),
			audio=OrderedSet(LLAudioRecording.from_dict(recording) for recording in obj["audio"]),
		)


class EntryMap(NamedTuple):
	"""Helper class to avoid code duplication when dealing with the various types of transcriptions"""

	name: str
	template: frozenset[str]
	field: OrderedSet[str]


type EntryMappings = list[EntryMap]


# NOTE: Roughly based on the current DB, pending access to the wikibase archive...
# NOTE: TitleCased
class Gender(StrEnum):
	MALE = "Male"
	FEMALE = "Female"
	INTERSEX = "Intersex"
	TRANS_MALE = "Transgender Male"
	TRANS_FEMALE = "Transgender Female"
	UNKNOWN = auto()


@dataclass(frozen=True)
class LLLanguage:
	"""Class storing a single LinguaLibre language & speaker level duo"""

	name: str
	iso: str | None  # NOTE: Matching ISO 639 Set 3 code, if any
	level: LanguageLevel

	@classmethod
	def from_dict(cls: type[Self], obj: Mapping) -> Self:
		"""Reshape after a JSON deser"""
		return cls(
			name=obj["name"],
			iso=obj["iso"],
			level=LanguageLevel(obj["level"]),
		)


@dataclass
class LLSpeaker:
	"""Class storing information about a single LinguaLibre speaker"""

	username: str
	gender: Gender | None
	place_id: str | None
	place: str | None
	languages: OrderedSet[LLLanguage]

	@classmethod
	def from_dict(cls: type[Self], obj: Mapping) -> Self:
		"""Reshape after a JSON deser"""
		return cls(
			username=obj["username"],
			gender=Gender(obj["gender"]) if obj["gender"] is not None else None,
			place_id=obj["place_id"],
			place=obj["place"],
			languages=OrderedSet(LLLanguage.from_dict(recording) for recording in obj["languages"]),
		)


@dataclass(frozen=True)
class LLRecording:
	"""Class storing information about a local LinguaLibre recording"""

	speaker: str
	utterance: str
	filename: str

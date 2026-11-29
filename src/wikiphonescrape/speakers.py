# SPDX-License-Identifier: BSD-3-Clause
from random import uniform
from time import sleep
from typing import ClassVar
from urllib.error import HTTPError
from urllib.parse import urlsplit

from iso639 import Language, LanguageNotFoundError
from orderedsets import OrderedSet
import orjson
import polars as pl
import regex
from rich.live import Live
import rich.progress
from rich.progress import track
from rich.spinner import Spinner
from rich.text import Text
from SPARQLWrapper import JSON, SPARQLWrapper
from SPARQLWrapper import __version__ as sparqlwrapper_version
from SPARQLWrapper.SmartWrapper import Bindings

from . import __version__ as our_version
from .config import (
	INTERIM_DATA_DIR,
	INTERIM_SPEAKER_DB,
	PLACES_DB,
	PROCESSED_DATA_DIR,
	RAW_DATA_DIR,
	SPEAKER_DB,
	console,
	logger,
	plain_logger,
)
from .types import Gender, LanguageLevel, LLAudioRecording, LLLanguage, LLRecording, LLSpeaker, WiktionaryEntry
from .utils import LL_TO_SIL, json_ser, sparql_safe_value

# Special-case hyphenated usernames we can't easily detect in build_speaker_list... ;'(
HYPHENATED_USERNAMES = frozenset(
	{
		"Alexbu-74",
		"Assia-elmoustaid",
		"Cantons-de-l'Est",
		"Ferry-ferrynugtinugroho2003",
		"Galex-713",
		"Houarn-ve",
		"Ieo-oc",
		"Ifig Flatrès - ROUDOUR",
		"Jérémy-Günther-Heinz Jähnick",
		"Marie-JulietteV",
		"Maïwenn-kz",
		"PJLC-Wiki",
		"Roll-Morton",
		"X-Javier",
	}
)

# Accounts also used for public events/places, with multiple anonymized (or not) speakers attached to them
MULTIUSER_ACCOUNTS = frozenset(
	{
		"LinguaLibreBooth",
		"BiblioCanet66",
		"BiblioPerpignan66",
		"Culex",
		"Madehub",
	}
)

# The filenames follow a specific pattern (barring a few exceptions, see below):
# LL-<lang_QID> (<lang_ISOp3>)-<username>-<utterance>.<file_ext>
# NOTE: Usernames can contain dashes,
#       and we don't really have a way to distinguish those slightly unexpected dashes
#       from *actual* dashes that could be found in the utterance...
SPEAKER_RE = regex.compile(r"^LL-(Q\d+ \([a-z]{3}\))-(.+?)-(.+)\.(\S+)$")
# Make the username group greedy, instead of the utterance, to double-check known hyphenated usernames...
HYPHENATED_SPEAKER_RE = regex.compile(r"^LL-(Q\d+ \([a-z]{3}\))-(.+)-(.+?)\.(\S+)$")
PROXY_SPEAKER_RE = regex.compile(r" \(.+\)$")


# NOTE: This is essentially SpeakerDB.build_speaker_list, but without any logging...
#       Keep both in sync, as I don't readily see a neat way of not duplicating this
#       while still keeping sensible logging in the SpeakerDB version...
def get_recording_info(filename: str, drop_proxy_users=False) -> tuple[str, str] | None:
	m = SPEAKER_RE.match(filename)
	if m:
		username = m.group(2)
		utterance = m.group(3)
		# Both, for when we need to extract the utterance after having fudged the username manually...
		string_blob = "".join(m.groups()[1:-1])  # f"{username}{utterance}"

		# Hyphenated usernames
		if utterance.count("-") >= 1 and any(username.startswith(user.split("-")[0]) for user in HYPHENATED_USERNAMES):
			m = HYPHENATED_SPEAKER_RE.match(filename)
			if m:
				potential_username = m.group(2)

				for user in HYPHENATED_USERNAMES:
					if potential_username.startswith(user):
						return user, string_blob[len(user) :]

		# NOTE: We don't filter out proxy recordings by default here,
		#       as we prefer a more explicit "unknown speaker" warning for those, rather than a parsing error warning.
		if drop_proxy_users:
			if any(f"({user})" in utterance for user in MULTIUSER_ACCOUNTS) or PROXY_SPEAKER_RE.search(username):
				return None
			if "(" in username and ")" not in username:
				return None

		return username, utterance
	return None


class SpeakerDB:
	# NOTE: LL's dedicated endpoint, *NOT* wikidata!
	ENDPOINT_URL: ClassVar[str] = "https://lingualibre.org/sparql"
	USER_AGENT: ClassVar[str] = (
		f"wikiphonescrape/{our_version} (https://github.com/NiLuJe/wikiphonescrape) SPARQLWrapper/{sparqlwrapper_version}"
	)

	def __init__(self) -> None:
		self.sparql = SPARQLWrapper(self.ENDPOINT_URL, agent=self.USER_AGENT, returnFormat=JSON)
		self.output_file = INTERIM_SPEAKER_DB

	@staticmethod
	def log_results(results: Bindings) -> None:
		for binding in results.bindings:
			plain_logger.debug(binding)

	def query_result(self, query) -> Bindings:
		self.sparql.setQuery(query)

		retries = 3
		while retries:
			retries -= 1

			try:
				bindings = Bindings(self.sparql.query())
			except HTTPError as e:
				logger.warning(t"Caught an HTTP error: <red>{e}</red>")

				# Abort for real at the end of our retries
				if retries == 0:
					raise

				# Otherwise, sleep a bit and try again
				sleep(61)

		# Log the full results when debugging
		self.log_results(bindings)

		return bindings

	def build_speaker_list(self) -> tuple[OrderedSet[str], OrderedSet[str]]:
		logger.info(t"Building speaker list from local recordings in <magenta>{RAW_DATA_DIR}</magenta>...")

		speakers = set()
		dropped_speakers = set()
		for _, _, files in RAW_DATA_DIR.walk():
			for name in files:
				if not name.endswith((".wav", ".mp3", ".ogg")):
					continue

				m = SPEAKER_RE.match(name)
				if m:
					# plain_logger.debug(
					# 	t"Lang={m.group(1)};User={m.group(2)};Utterance={m.group(3)};FileType={m.group(4)}"
					# )

					username = m.group(2)
					utterance = m.group(3)

					# Check if this may be one of our known hyphenated usernames...
					if utterance.count("-") >= 1 and any(
						username.startswith(user.split("-")[0]) for user in HYPHENATED_USERNAMES
					):
						# Match again, this time in full, based on a slightly less strict RE.
						# While the standard RE can be too strict (assuming hyphen as a field delimiter),
						# this one is definitely too loose, and may include some part of the utterance,
						# if that utterance includes hyphens (as can be common in French place names).
						m = HYPHENATED_SPEAKER_RE.match(name)
						if m:
							# plain_logger.debug(
							# 	t"[Hyphenated Match] Lang={m.group(1)};User={m.group(2)};Utterance={m.group(3)};FileType={m.group(4)}"
							# )

							potential_username = m.group(2)

							for user in HYPHENATED_USERNAMES:
								if potential_username.startswith(user):
									# Only log *once* per username
									if user not in speakers:
										logger.log(
											"NOTICE",
											t"Caught hyphenated username <blue>{user}</blue> (<cyan>{name}</cyan>)",
										)

									speakers.add(user)

									# Also keep track of what we drop, for debugging
									dropped_speakers.add(username)

									# Neuter it so we don't add the incomplete one at the bottom of this iteration
									username = None
									break

					# Check if this looks like a proxy recording, which follow a specific format: A.Nonymous (BoothAccount)
					if username:
						# The anonymized name given *may* include hyphens, so, we check the utterance with a small list of known accounts,
						# as well as just anything between parens trailing the strict username match.
						if any(f"({user})" in utterance for user in MULTIUSER_ACCOUNTS) or PROXY_SPEAKER_RE.search(
							username
						):
							# Only log *once* per username
							if username not in dropped_speakers:
								# NOTE: The logged username may be incomplete, as we do *NOT* special-case hyphenated usernames for these accounts ;).
								logger.warning(
									t"Dropping potential proxy account <blue>{username}</blue> (<cyan>{name}</cyan>)"
								)

							dropped_speakers.add(username)
							username = None

					if username:
						if "(" in username and ")" not in username:
							# Leftover from an hyphenated proxy account, drop it...
							if username not in dropped_speakers:
								# NOTE: The logged username may be incomplete, as we do *NOT* special-case hyphenated usernames for these accounts ;).
								logger.warning(
									t"Dropping potential hyphenated proxy account <blue>{username}</blue> (<cyan>{name}</cyan>)"
								)

							dropped_speakers.add(username)
							username = None

					# Guarded in case we handled a tricky username earlier...
					if username:
						speakers.add(username)
				else:
					# NOTE: Some outliers follow a different format, usually LL-<lang>-<user>-... or LL-<user>-<lang>-,
					#       but we ignore those for simplicity's sake.
					#       They're usually from known contributors, so we shouldn't really miss any speaker this way.
					logger.debug(t"Failed to extract username from filename <red>{name}</red>")

		# Recap what we dropped
		dropped_speakers = sorted(dropped_speakers)
		plain_logger.debug(t"Dropped usernames: {';'.join(dropped_speakers)}")

		# Lexicographical sort, so that we always process in the same order
		return OrderedSet(sorted(speakers)), OrderedSet(dropped_speakers)

	def get_speaker_data(self, speaker_name: str) -> LLSpeaker | None:
		logger.info(t"Querying data for speaker <blue>{speaker_name}</blue>...")

		logger.info(t"Requesting the speaker <green>ID</green>...")
		query = self.query_speaker_id(speaker_name)
		results = self.query_result(query)

		ids = results.getValues("speakerId")
		if not ids:
			logger.warning(t"Failed to identify speaker <yellow>{speaker_name}</yellow>")
			return None

		# There should only be a single ID
		speaker_uri = ids[0].value
		# It's a URI, and we only care about the path part
		uri_parts = urlsplit(speaker_uri)
		id = uri_parts.path.split("/")[-1]

		logger.info(t"Requesting the speaker <green>data</green>...")
		query = self.query_speaker_data(id)
		results = self.query_result(query)

		# Grab a few things of potential interest...
		residence = None
		gender = None
		languages = []
		for b in results.bindings:
			# Grab the predicate's value
			predicate = sparql_safe_value(b, "predicate")
			if not predicate:
				continue

			match predicate:
				# P14: Place of residence
				case "https://lingualibre.org/prop/direct/P14":
					label = sparql_safe_value(b, "objectLabel")

					if residence:
						logger.warning(t"Ignoring secondary place of residence: <yellow>{label}</yellow>")
						break
					else:
						residence = label

				# P4: Language
				case "https://lingualibre.org/prop/direct/P4":
					label = sparql_safe_value(b, "objectLabel")

					if label:
						languages.append(label)

				# P8: Gender
				case "https://lingualibre.org/prop/direct/P8":
					label = sparql_safe_value(b, "objectLabel")

					if label:
						try:
							gender = Gender(label.title())
						except ValueError:
							logger.warning(t"Encountered an unexpected Gender value: <red>{label}</red>")

		logger.info(t"Requesting the speaker <green>languages</green>...")
		query = self.query_speaker_languages_with_level(id)
		results = self.query_result(query)

		# NOTE: This comes in a different order than the earlier data query,
		#       and we prefer the order from that earlier query...
		language_levels = dict()
		for b in results.bindings:
			name = sparql_safe_value(b, "languageLabel")
			if name is None:
				logger.warning("No languageLabel in the results!")
				continue

			try:
				# Fudge language names to match the SIL db...
				sil_name = LL_TO_SIL.get(name, name)
				language = Language.match(sil_name, strict_case=False)
				iso = language.part3
			except LanguageNotFoundError as e:
				logger.warning(t"No ISO 639 code for language <green>{name}</green>: <red>{e}</red>")
				iso = None

			level = sparql_safe_value(b, "languageLevelLabel")
			if level is None:
				level = "unknown"

			language_levels[name] = (iso, level)

		speaker_langues = OrderedSet()
		for name in languages:
			iso, level = language_levels[name]
			try:
				level = LanguageLevel(level.capitalize())
			except ValueError:
				logger.warning(t"Encountered an unexpected LanguageLevel value: <red>{level}</red>")
				level = LanguageLevel.UNKNOWN

			speaker_langues.add(LLLanguage(name, iso, level))

		return LLSpeaker(
			speaker_name,
			gender,
			residence,
			None,
			speaker_langues,
		)

	def build_speaker_db(self) -> None:
		speakers, _ = self.build_speaker_list()

		with self.output_file.open("wb") as f:
			for speaker in track(speakers, console=console, description="Querying..."):
				data = self.get_speaker_data(speaker)
				if data is not None:
					f.write(orjson.dumps(data, default=json_ser, option=orjson.OPT_APPEND_NEWLINE))

				# Don't hammer the endpoint, and show a fancy spinner to the user while we wait...
				fps = 20
				delay = round(uniform(1.0, 1.75) * fps)
				logger.debug(f"Sleeping for <green>{delay / fps:.2f}</green> seconds...")

				with Live(
					Spinner(name="clock", text=Text("Sleeping...", style="green")),
					console=console,
					refresh_per_second=fps,
				):
					for _ in range(delay):
						sleep(1 / fps)

		logger.success(t"Done! Speaker database written to <magenta>{self.output_file}</magenta>")

	# c.f., https://commons.wikimedia.org/wiki/Help:Lingua_Libre/SPARQL#Speakers
	# No idea where one could get the actual proplist, though :/.
	# Maaaybe via wikibase-cli, but that would require the archive wiki to still be up (it hasn't been brought back up since the PHP2Shell audit (yet?))
	# wb -i https://archive.lingualibre.org/ -e https://lingualibre.org/sparql props
	@staticmethod
	def query_speaker_id(name: str) -> str:
		return f"""SELECT ?speakerName ?speakerId
WHERE {{
  VALUES ?speakerName {{ "{name}" }}
  BIND ( STRLANG(?speakerName, "en") AS ?speakerLabel )
  # P2: instance of; Q3: speaker.
  ?speakerId prop:P2 entity:Q3 ; rdfs:label ?speakerLabel .
}}"""

	@staticmethod
	def query_speaker_data(qid: str) -> str:
		return f"""SELECT ?predicate ?object ?objectLabel
WHERE {{
  entity:{qid} ?predicate ?object .
  SERVICE wikibase:label {{
    bd:serviceParam wikibase:language "[AUTO_LANGUAGE],en" .
  }}
}}"""

	@staticmethod
	def query_speaker_languages(qid: str) -> str:
		return f"""SELECT ?languages ?languagesLabel
WHERE {{
  entity:{qid} prop:P4 ?languages .
  SERVICE wikibase:label {{
    bd:serviceParam wikibase:language "[AUTO_LANGUAGE],en" .
  }}
}}"""

	@staticmethod
	# NOTE: This *does* list language levels, but it also lists the recordings,
	#       which is *NOT* going to fly on most languages, given the amount of recordings ;).
	def query_records(lang_id: str = "Q209") -> str:
		return f"""select ?record ?recordLabel ?speakerLabel ?languageLabel ?languageLevelLabel
WHERE {{
  ?record prop:P2 entity:Q2   # Filter: P2 'instance of' is Q2 'record'
    ; prop:P4 entity:{lang_id} .   # AND P4 'language' is (e.g., Q209 'Breton')
  ?record prop:P5 ?speaker .  # Assign value: record's P5 'speaker' into ?speaker
  ?record prop:P4 ?language . # Assign value: record's P4 'language' into ?language

  ?speaker llp:P4 ?languageStatement .    # P4 'language'
  ?languageStatement llv:P4 ?language .   # P4 'language'
  ?languageStatement llq:P16 ?languageLevel . # P16 'language level'
  # Adds labels
  SERVICE wikibase:label {{
    bd:serviceParam wikibase:language "[AUTO_LANGUAGE],en" .
  }}
}} ORDER BY ?languageLabel ?languageLevelLabel"""

	@staticmethod
	# This did help mangle query_speaker_languages into also yielding the levels...
	# NOTE: Some users use strange literals instead of a human-readable string (e.g., t17327451) for *some* languages (e.g., Yug)...
	#       We see that in a very small amount of cases, but there's only a single occurrence for each,
	#       which means they do not *universally* match to a given language level,
	#       as it would with a system like https://commons.wikimedia.org/wiki/Commons:Babel
	#       TL;DR: Given the lack of Wiki archive to try to look these up, I can't really tell much more,
	#              so we map them to "unknown" for now...
	def query_speaker_languages_with_level(qid: str) -> str:
		return f"""SELECT ?languageLabel ?languageLevelLabel
WHERE {{
  entity:{qid} llp:P4 ?languageStatement .    # P4 'language'
  ?languageStatement llv:P4 ?language .   # P4 'language'
  ?languageStatement llq:P16 ?languageLevel . # P16 'language level'
  SERVICE wikibase:label {{
    bd:serviceParam wikibase:language "[AUTO_LANGUAGE],en" .
  }}
}}"""


class EntsResolution:
	"""Small container class to isolate entity resolution"""

	def __init__(self) -> None:
		self.input_file = INTERIM_SPEAKER_DB
		self.output_file = SPEAKER_DB
		self.entities_lut = PLACES_DB

		# Entities DB
		self.entities = dict()

	def resolve_ent(self, ent_id: str) -> str | None:
		if not ent_id:
			# Huh oh...
			return None

		return self.entities.get(ent_id, None)

	def resolve(self) -> None:
		# NOTE: Ingested line by line to keep it scalable (not that it matters much here ;p)
		logger.info(f"Loading entities DB from <magenta>{self.entities_lut}</magenta>")
		with rich.progress.open(self.entities_lut, "rb", console=console) as f:
			for line in f:
				entity = orjson.loads(line)
				for k, v in entity.items():
					self.entities[k] = v

		# Data wrangling
		logger.info(f"Loading data from <magenta>{self.input_file}</magenta>")
		lf = pl.scan_ndjson(self.input_file)

		# Schema for get_ent_label return data types
		ent_dtype = pl.String

		# Resolve entities
		def get_ent_label(entities: pl.Series) -> pl.Series:
			return pl.Series((self.resolve_ent(ent) for ent in entities), dtype=ent_dtype)

		logger.info("Resolving entities")
		lf = lf.with_columns(
			place=pl.col("place_id").map_batches(get_ent_label, return_dtype=ent_dtype),
		)

		# Dump back to JSONL
		lf.sink_ndjson(self.output_file)

		logger.success(f"Dataset written back to <magenta>{self.output_file}</magenta>")


class Merge:
	"""Small container class to handle the merge of local recording files info into the extracted data"""

	def __init__(self, lang: Language) -> None:
		self.lang_p1 = lang.part1  # ISO 639 Set 1
		self.lang = lang.part3  # ISO 639 Set 3
		self.extraction_data = INTERIM_DATA_DIR / f"{self.lang_p1}_wtp_heuristics.jsonl"
		self.output_file = PROCESSED_DATA_DIR / f"{self.lang}.jsonl"
		self.speaker_db = SPEAKER_DB
		self.recordings_dir = RAW_DATA_DIR / self.lang

	def build_recording_blacklist(self) -> set:
		"""Walk the extracted data to collect existing LL recordings"""

		blacklist = set()

		with rich.progress.open(self.extraction_data, "rb", console=console) as f:
			for line in f:
				entry = WiktionaryEntry.from_dict(orjson.loads(line))

				for recording in entry.audio:
					blacklist.add(recording.file)

		return blacklist

	def build_recording_list(self) -> dict[str, LLRecording]:
		"""Walk the local LL recordings, and build an utterance-keyed map of files not already found in our extracted data"""

		blacklist = self.build_recording_blacklist()
		recordings = dict()

		for _, _, files in track(self.recordings_dir.walk(), console=console, description="Walking..."):
			for name in files:
				if not name.endswith((".wav", ".mp3", ".ogg")):
					continue

				if name in blacklist:
					logger.info(t"Skipping <green>{name}</green> (already in our data)")
					continue

				# NOTE: This *will* return proxy usernames, which we do not have in our database,
				#       so these will trip an "unknown speaker" warning later.
				#       But this is less confusing than tripping *this* warning,
				#       because parsing the username is not the issue with proxy recordings.
				t = get_recording_info(name)
				if t is not None:
					speaker, utterance = t
				else:
					logger.warning(t"Unable to extract speaker & utterance from <blue>{name}</blue>")
					continue

				recordings[utterance] = LLRecording(speaker, utterance, name)

		return recordings

	def load_speaker_db(self) -> dict[str, LLSpeaker]:
		"""Return a speaker-keyed map of known speakers from our local Speaker DB"""

		speakers = dict()

		with rich.progress.open(self.speaker_db, "rb", console=console) as f:
			for line in f:
				speaker = LLSpeaker.from_dict(orjson.loads(line))

				speakers[speaker.username] = speaker

		return speakers

	def merge(self) -> None:
		"""Merge new local recordings into the extracted data"""

		speakers = self.load_speaker_db()
		recordings = self.build_recording_list()

		with (
			rich.progress.open(self.extraction_data, "rb", description="Merging...", console=console) as infh,
			self.output_file.open("wb") as outfh,
		):
			for line in infh:
				entry = WiktionaryEntry.from_dict(orjson.loads(line))

				recording = recordings.get(entry.title)
				if recording is None:
					outfh.write(orjson.dumps(entry, default=json_ser, option=orjson.OPT_APPEND_NEWLINE))
					continue

				speaker = speakers.get(recording.speaker)
				if speaker is None:
					logger.log(
						"NOTICE", t"Unknown speaker <red>{recording.speaker}</red> (<blue>{recording.filename}</blue>)"
					)

					outfh.write(orjson.dumps(entry, default=json_ser, option=orjson.OPT_APPEND_NEWLINE))
					continue

				speaker_lang = None
				for language in speaker.languages:
					if language.iso == self.lang:
						speaker_lang = language
						break

				if speaker_lang is None:
					logger.warning(
						t"Unable to find speaker's language level for <red>{speaker.username}</red> (<blue>{recording.filename}</blue>)"
					)
					level = None
					# Non-fatal
				else:
					# TODO: Cast to the proper enum once implemented.
					#       For now, we fudge ours to match the Wiktionary template format.
					if speaker_lang.level is LanguageLevel.UNKNOWN:
						level = None
					else:
						# NOTE: The Wiktionary side omits the "level" suffix, match that.
						level = str(speaker_lang.level).split()[0].lower()

				audio = LLAudioRecording(speaker.place, None, level, recording.utterance, recording.filename)
				entry.audio.add(audio)
				logger.info(
					t"Inserted recording <blue>{recording.filename}</blue> into entry <green>{entry.title}</green>"
				)

				# Drop that recording so we can check if we have leftovers...
				del recordings[entry.title]

				outfh.write(orjson.dumps(entry, default=json_ser, option=orjson.OPT_APPEND_NEWLINE))

		# Warn & log orphaned entries
		# NOTE: This isn't necessarily because something went wrong,
		#       there may just be recordings done for utterances that either
		#       do not have an entry in the Wiktionary,
		#       or match an entry we filtered out because it lacked a valid transcription.
		#       This also includes all the recordings made by proxy speakers,
		#       which we can't match to an actual speaker with fixed information.
		if (orphans := len(recordings)) > 0:
			logger.warning(t"Left with <red>{orphans}</red> orphaned local recordings")

			for recording in recordings.values():
				plain_logger.debug(recording.filename)

		logger.success(t"Final dataset written to <magenta>{self.output_file}</magenta>")

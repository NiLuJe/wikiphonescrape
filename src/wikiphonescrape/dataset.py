# SPDX-License-Identifier: BSD-3-Clause
from functools import partial
from itertools import batched
import multiprocessing as mp

import librosa
import meteorjson as orjson
from more_itertools import ilen
import numpy as np
import polars as pl
import rich.progress

from .config import PROCESSED_DATA_DIR, RAW_DATA_DIR, console, logger


def process_audio_filename(filename: str, sr: float = 16_000, lang: str = "fra") -> np.ndarray:
	# NOTE: Wikipedia replaces spaces with underscores...
	filepath = RAW_DATA_DIR / lang / filename.replace("_", " ")

	# Gracefully handle missing files
	if not filepath.exists():
		logger.log("NOTICE", t"<magenta>{filepath}</magenta> doesn't exist, dropping this row!")
		return np.ndarray(0, np.float32)

	# NOTE: This will resample as needed (set sr to None for no resampling).
	audio, sr = librosa.load(filepath, sr=sr)

	return audio


def decode_audio_batch(batch: pl.Series, lang: str = "fra") -> pl.Series:
	return pl.Series((process_audio_filename(item, lang=lang) for item in batch), dtype=pl.List(pl.Float32))


def export_to_polars(lang: str, slow_decode: bool = False) -> None:
	logger.info(t"Loading {lang} JSONL dataset...")

	ds_json_path = PROCESSED_DATA_DIR / f"{lang}.jsonl"
	ds_json_audio_path = PROCESSED_DATA_DIR / f"{lang}_audio.jsonl"
	ds_parquet_path = ds_json_path.with_suffix(".parquet")

	lf = pl.scan_ndjson(ds_json_path)
	# We only want entries with an audio recording,
	# then to explode list elements into a dedicated row,
	# then to unnest our LLAudioRecording struct into dedicated columns,
	# then drop rows with an empty filename.
	lf = lf.filter(pl.col("audio").list.len() > 0).explode("audio").unnest("audio").filter(pl.col("file") != "")

	if not slow_decode:
		# Polars' map_batches can't reeally do much for us here, so, switch to mp instead...
		lf.sink_ndjson(ds_json_audio_path)
		logger.success(t"Audio dataset exported to <magenta>{ds_json_audio_path}</magenta>")
		del lf

		return decode_dataset_mp(lang)
	else:
		# NOTE: kept in for archeological purposes. This is slow, as it decodes files one by one.
		decode_batch = partial(decode_audio_batch, lang=lang)

		# Batched audio decoding, so users don't have to carry the files,
		# then drop rows we failed to decode
		lf = lf.with_columns(audio=pl.col("file").map_batches(decode_batch, return_dtype=pl.List(pl.Float32))).filter(
			pl.col("audio").list.len() > 0
		)
		lf.sink_parquet(ds_parquet_path)

		logger.success(t"Audio dataset exported to <magenta>{ds_parquet_path}</magenta>")


def process_json_line(f: bytes, lang: str) -> dict:
	row = orjson.loads(f)

	row["audio"] = process_audio_filename(row["file"], lang=lang)
	return row


def get_schema() -> pl.Schema:
	# NOTE: Too many NULLs in the various lists make schema discovery tricky, so enforce the proper one explicitly, or concat won't be happy in case of conflicts...
	return pl.Schema(
		{
			"title": pl.String,
			"broad_ipa": pl.List(pl.String),
			"narrow_ipa": pl.List(pl.String),
			"usual_ipa": pl.List(pl.String),
			"loc": pl.String,
			"ipa": pl.String,
			"level": pl.String,
			"utterance": pl.String,
			"file": pl.String,
			"audio": pl.List(pl.Float32),
		}
	)


def decode_dataset_mp(lang: str) -> None:
	ds_json_audio_path = PROCESSED_DATA_DIR / f"{lang}_audio.jsonl"
	shards_glob = f"{lang}_shard-*.parquet"
	ds_sharded_glob = PROCESSED_DATA_DIR / shards_glob
	ds_parquet_path = PROCESSED_DATA_DIR / f"{lang}.parquet"

	process_fn = partial(process_json_line, lang=lang)

	# NOTE: Mimic mp.Pool.map's default chunksize logic,
	#       c.f., https://github.com/python/cpython/blob/5dbe2ac850b7b180685ed6008d5b9d459fd4934f/Lib/multiprocessing/pool.py#L461-L464
	worker_count = mp.cpu_count()
	with ds_json_audio_path.open("rb") as f:
		row_count = ilen(f)
	chunksize, extra = divmod(row_count, worker_count * 4)
	if extra:
		chunksize += 1

	# NOTE: Lower this if the export OOMs
	# See also https://github.com/apcamargo/parquet-stream-writer instead of our own quick hack...
	shard_size = 8 << 10

	with rich.progress.open(ds_json_audio_path, "rb", console=console, description="Decoding...") as infh:
		with mp.Pool(processes=worker_count) as pool:
			# NOTE: We don't want to consume the entire input file upfront, so, use imap instead of map.
			#       More importantly, map is also blocking, so we'd need to also consume the *results* in bulk,
			#       and that'd require *way* too much memory.
			results = pool.imap(process_fn, infh, chunksize=chunksize)

			# NOTE: We shard the decoded data and write it in batch so as to keep memory consumption in check,
			#       as the full uncompressed audio may not fit in RAM.
			for i, batch in enumerate(batched(results, shard_size, strict=False)):
				# Filter out decoding failures
				batch = filter(lambda e: e["audio"].size > 0, batch)

				# Make the filename sorting friendly by zero-padding the shard index
				shard = PROCESSED_DATA_DIR / f"{lang}_shard-{i:04}.parquet"

				lf = pl.LazyFrame(batch, schema=get_schema())
				lf.sink_parquet(shard)
				del lf

	logger.info(t"Loading sharded dataset...")
	lf = pl.scan_parquet(ds_sharded_glob, glob=True)
	logger.info(t"Writing it back as a single file...")
	lf.sink_parquet(ds_parquet_path)

	# Delete intermediary shards
	logger.info(t"Removing intermediary shards...")
	for p in PROCESSED_DATA_DIR.glob(shards_glob):
		p.unlink()

	logger.success(t"Decoded audio dataset exported to <magenta>{ds_parquet_path}</magenta>")

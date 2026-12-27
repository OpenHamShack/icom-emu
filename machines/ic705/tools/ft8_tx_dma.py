#!/usr/bin/env python3
"""Compare independent DMA-source RAM snapshots with every captured SSIF0 frame.

Input traces contain private guest RAM. Keep both inputs and detailed output in
private/. This does not attribute guest-generated data to an app or firmware.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import wave
from pathlib import Path

import numpy as np


def compare(wav: Path, events: list[dict], channel: int = 0) -> dict:
    if channel not in (0, 1):
        raise ValueError("invalid SSIF channel slot")
    with wave.open(str(wav)) as w:
        if (w.getframerate(), w.getsampwidth(), w.getnchannels()) != (48000, 2, 2):
            raise ValueError("expected 48 kHz PCM16 stereo")
        pcm = w.readframes(w.getnframes())
    rows, source_rows, source_words, emitted_batches = [], [], [], []
    late_writes = {}
    preserved_tgfa = {}
    source = hashlib.sha256()
    cursor = mismatch_frames = slot_resets = initial_skipped_words = 0
    pending = None
    previous = {}
    with Path(str(wav) + ".dma.jsonl").open() as trace:
        for line in trace:
            row = json.loads(line)
            raw = bytes.fromhex(row.pop("ram_hex"))
            if len(raw) != row["count"] or len(raw) % 8 or row["frame"] != cursor:
                raise ValueError(f"incomplete DMA trace at frame {cursor}")
            words = np.frombuffer(raw, "<u4")
            slot = row["first_slot"]
            if slot not in (0, 1) or ((row.get("ssicr", 0) >> 22) & 3):
                raise ValueError("trace is not two-slot I2S")
            if int(words[0]) != row["first_word"]:
                raise ValueError("independent RAM read differs from first DMA word")
            k = len(rows)
            key = (row["channel"], row["set"], row["src"])
            row["repeats_previous_same_set"] = previous.get(key) == raw
            previous[key] = raw
            values = (words >> 16).astype("<u2")
            pairs, origins, indices = [], [], []
            if slot == 0:
                if pending is not None:
                    slot_resets += 1
                pending = None
                start, end = 0, len(values)
            else:
                if pending is not None:
                    value, block, index = pending
                    pairs.append([value, int(values[0])])
                    origins.append([block, k])
                    indices.append([index, 0])
                else:
                    initial_skipped_words += 1
                start, end = 1, len(values) - 1
                pending = (int(values[-1]), k, len(values) - 1)
            block_pairs = values[start:end].reshape(-1, 2)
            pairs.extend(block_pairs.tolist())
            origins.extend([[k, k]] * len(block_pairs))
            indices.extend(np.arange(start, end).reshape(-1, 2).tolist())
            ram_pcm = np.asarray(pairs, dtype="<u2").tobytes()
            n = len(pairs)
            actual = pcm[cursor * 4:(cursor + n) * 4]
            if len(actual) != len(ram_pcm):
                raise ValueError("DMA trace extends beyond WAV")
            mismatch_frames += int(np.count_nonzero(np.any(
                np.frombuffer(actual, "<u2").reshape(-1, 2) !=
                np.asarray(pairs, dtype="<u2"), axis=1)))
            source.update(ram_pcm)
            source_rows.extend(origins)
            source_words.extend(indices)
            emitted_batches.extend([k] * n)
            rows.append(row)
            m = row.get("mtu4") or {}
            if (m.get("protected_flags", 0) & 1 and
                    m["protected_clear_ns"] >= rows[0]["guest_ns"]):
                preserved_tgfa[m["protected_clear_ns"]] = {
                    key: m[key] for key in ("protected_clear_ns", "protected_flags",
                                            "protected_read_ns", "protected_read_value",
                                            "protected_write_value")}
            if "tgra_write_ns" in m:
                step = (m["tgra_new"] - m["tgra_old"]) & 0xffff
                elapsed = (m["tgra_write_cnt"] - m["tgra_old"]) & 0xffff
                if 0 < step <= elapsed < 0x8000:
                    late_writes[m["tgra_write_ns"]] = dict(
                        write_ns=m["tgra_write_ns"], old=m["tgra_old"], new=m["tgra_new"],
                        counter=m["tgra_write_cnt"], target_step_counts=step,
                        elapsed_counts=elapsed, lateness_counts=elapsed - step,
                        next_compare_delay_counts=(m["tgra_new"] - m["tgra_write_cnt"]) & 0xffff)
            cursor += n
    if cursor * 4 != len(pcm) or not rows:
        raise ValueError("DMA trace does not cover every WAV frame")
    intervals = [b["guest_ns"] - a["guest_ns"] for a, b in zip(rows, rows[1:])]
    alternation_errors = sum(a["set"] == b["set"] for a, b in zip(rows, rows[1:]))
    correlated = []
    for event in events:
        frame = event["frame"]
        if frame < 4 or frame + 3 >= cursor:
            raise ValueError("phase event outside traced samples")
        # Keep both slots' source identities: cross-batch stereo pairs remain
        # observable even when the phase analyser selects the other waveform.
        k = source_rows[frame][channel]
        window = sorted({origin[channel] for origin in source_rows[frame - 4:frame + 4]})
        internal = len(window) == 1
        correlated.append(dict(event, dma=rows[k],
                               previous_dma=rows[source_rows[frame - 1][channel]],
                               phase_window_dma=[rows[index] for index in window],
                               source_word_index=source_words[frame][channel],
                               emitted_guest_ns=rows[emitted_batches[frame]]["guest_ns"],
                               wav_byte_offset=44 + 4 * frame,
                               within_one_ram_snapshot=internal,
                               guest_ram_equal=mismatch_frames == 0))
    return dict(frames=cursor, blocks=len(rows), mismatch_frames=mismatch_frames,
                ram_pcm_sha256=source.hexdigest(), wav_pcm_sha256=hashlib.sha256(pcm).hexdigest(),
                min_interval_ns=min(intervals, default=0),
                max_interval_ns=max(intervals, default=0),
                alternation_errors=alternation_errors, slot_resets=slot_resets,
                initial_skipped_words=initial_skipped_words,
                trailing_pending_words=int(pending is not None),
                overrun_blocks=sum(bool(row.get("chstat", 0) & 0x60) for row in rows),
                late_compare_writes=list(late_writes.values()),
                protected_timer_clears=((rows[-1].get("mtu4") or {}).get("protected_clears", 0) -
                                        (rows[0].get("mtu4") or {}).get("protected_clears", 0)),
                sampled_preserved_tgfa_events=list(preserved_tgfa.values()),
                events=correlated)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("run", type=Path)
    a = ap.parse_args()
    measurement = json.loads((a.run / "result.json").read_text())
    result = compare(a.run / "tx.wav", measurement["phase"]["events"],
                     int(measurement["channel"] == "R"))
    (a.run / "dma-result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({k: v for k, v in result.items() if k != "events"}, indent=2))


if __name__ == "__main__":
    main()

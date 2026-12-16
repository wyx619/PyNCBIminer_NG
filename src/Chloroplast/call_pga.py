"""Thin orchestration layer for the in-process Python PGA annotation engine.

This module owns only workflow concerns: resume filtering, temporary workspace
preparation, invoking :func:`Chloroplast.pga.annotate`, copying annotated records
into ``pga_output`` and merging them back into the original GenBank files with
``.gb.old`` backups. Biological annotation stays inside the ``pga`` package.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
import threading
from collections.abc import Callable
from pathlib import Path

from .pga import AnnotationConfig, annotate
from .pga.blast import BlastError, BlastPaths

LogEmitter = Callable[[str, str | None], object]

_ANNOTATION_ERRORS = (OSError, ValueError, RuntimeError, KeyError, TypeError)

MAX_ANNOTATION_THREADS = 3

_CLADE_REFERENCE_FOLDERS = {
    "Angiosperms": "angiosperms",
    "Gymnosperms": "gymnosperms",
}


def _default_emit_log(message: str, level: str | None = None) -> None:
    print(message)


def _clean_stem(stem: str) -> str:
    return stem.replace("_reannotated", "")


def _package_reference_dir(clade: str) -> Path | None:
    folder = _CLADE_REFERENCE_FOLDERS.get(clade)
    if folder is None:
        return None
    package_dir = Path(__file__).resolve().parent / "pga"
    if getattr(sys, "frozen", False):
        bundle_dir = getattr(sys, "_MEIPASS", None)
        if isinstance(bundle_dir, str):
            bundled = Path(bundle_dir) / "Chloroplast" / "pga" / "reference" / folder
            if bundled.is_dir():
                return bundled
        beside_executable = (
            Path(sys.executable).resolve().parent
            / "Chloroplast"
            / "pga"
            / "reference"
            / folder
        )
        if beside_executable.is_dir():
            return beside_executable
    return package_dir / "reference" / folder


def _resolve_reference_dir(
    clade: str, ref_folder: str | None, emit_log: LogEmitter
) -> Path | None:
    if clade in _CLADE_REFERENCE_FOLDERS:
        reference_dir = _package_reference_dir(clade)
        if reference_dir is None:
            emit_log(f"Unknown reference clade: {clade}", "ERROR")
            return None
    elif clade == "User defined":
        if not ref_folder:
            emit_log("Reference genome not found.", "WARNING")
            return None
        reference_dir = Path(ref_folder)
    else:
        emit_log(f"Unknown reference clade: {clade}", "ERROR")
        return None

    if not reference_dir.is_dir() or not any(reference_dir.iterdir()):
        emit_log("Reference genome not found.", "WARNING")
        return None
    return reference_dir


def _bundled_blast_candidates() -> list[Path]:
    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        bundle_dir = getattr(sys, "_MEIPASS", None)
        if isinstance(bundle_dir, str):
            candidates.append(Path(bundle_dir) / "blast")
        candidates.append(Path(sys.executable).resolve().parent / "blast")
    candidates.append(Path(__file__).resolve().parents[2] / "blast")
    candidates.append(Path.cwd() / "blast")
    return candidates


def _resolve_blast_dir(emit_log: LogEmitter) -> tuple[bool, Path | None]:
    """Prefer BLAST+ from PATH, otherwise use the bundled ``blast/`` directory.

    Returning ``None`` as the directory tells the engine to resolve executables
    from the environment PATH.
    """
    try:
        BlastPaths.resolve()
    except BlastError:
        pass
    else:
        emit_log("Using BLAST+ from system PATH.", "INFO")
        return True, None

    for candidate in _bundled_blast_candidates():
        try:
            BlastPaths.resolve(directory=candidate)
        except BlastError:
            continue
        emit_log(f"Using BLAST+ from {candidate}", "INFO")
        return True, candidate

    emit_log(
        "BLAST+ not found in PATH or in the bundled blast directory. "
        "Install BLAST+ or provide blastn, tblastn and makeblastdb in blast/.",
        "ERROR",
    )
    return False, None


def _default_annotation_threads(pending_count: int) -> int:
    """Cap concurrent targets so BLAST+ leaves CPU headroom for the GUI thread."""
    cpu_count = max(1, os.cpu_count() or 1)
    return max(1, min(cpu_count, pending_count, MAX_ANNOTATION_THREADS))


def _check_input_folder(in_folder: Path, emit_log: LogEmitter) -> bool:
    if not in_folder.is_dir() or not any(in_folder.iterdir()):
        emit_log("Input genome not found.", "WARNING")
        return False
    return True


def _recover_previous_temp(
    in_folder: Path, out_folder: Path, emit_log: LogEmitter
) -> None:
    temp_folder = in_folder / "pga_temp"
    if not temp_folder.exists():
        return
    temp_out = temp_folder / "output"
    if temp_out.exists():
        existing_gb = sorted(
            temp_out.glob("*.gb"), key=lambda path: path.name.casefold()
        )
        if existing_gb:
            emit_log(
                f"Found {len(existing_gb)} files from previous run in temp folder",
                "INFO",
            )
            out_folder.mkdir(parents=True, exist_ok=True)
            recovered_count = 0
            for source in existing_gb:
                destination = out_folder / source.name
                if not destination.exists():
                    shutil.copy2(source, destination)
                    recovered_count += 1
                    emit_log(f"Recovered: {source.name}", "INFO")
            if recovered_count > 0:
                emit_log(f"Recovered {recovered_count} files", "INFO")
    emit_log("Cleaning up previous temp folder...", "INFO")
    shutil.rmtree(temp_folder, ignore_errors=True)


def _get_pending_genomes(
    in_folder: Path, ori_gb_folder: Path, emit_log: LogEmitter
) -> tuple[list[Path], set[str], int, int] | None:
    out_folder = in_folder / "pga_output"
    annotated_stems: set[str] = set()
    if out_folder.exists():
        gb_files = list(out_folder.glob("*.gb"))
        annotated_stems = {_clean_stem(f.stem) for f in gb_files}
        if annotated_stems:
            emit_log(f"Found {len(annotated_stems)} already annotated genomes", "INFO")

    if ori_gb_folder.exists():
        old_files = {
            f.name[: -len(".gb.old")] for f in ori_gb_folder.glob("*.gb.old")
        }
        if old_files:
            already_fixed = len(old_files)
            emit_log(
                f"Found {already_fixed} already fixed genomes in original folder",
                "INFO",
            )
            annotated_stems |= {_clean_stem(stem) for stem in old_files}

    fasta_files = sorted(
        (
            f
            for f in in_folder.iterdir()
            if f.is_file() and f.suffix.lower() in {".fasta", ".fa"}
        ),
        key=lambda path: path.name.casefold(),
    )
    if not fasta_files:
        emit_log("No FASTA files found in input folder.", "WARNING")
        return None

    fasta_stems = {_clean_stem(f.stem) for f in fasta_files}
    pending_stems = fasta_stems - annotated_stems
    pending_files = [f for f in fasta_files if _clean_stem(f.stem) in pending_stems]
    return pending_files, pending_stems, len(pending_stems), len(fasta_stems)


def _prepare_workspace(
    in_folder: Path, pending_files: list[Path]
) -> tuple[Path, Path]:
    temp_folder = in_folder / "pga_temp"
    target_folder = temp_folder / "target"
    output_folder = temp_folder / "output"
    target_folder.mkdir(parents=True, exist_ok=True)
    output_folder.mkdir(parents=True, exist_ok=True)
    for source in pending_files:
        shutil.copy2(source, target_folder / source.name)
    return target_folder, output_folder


def _copy_outputs(source_folder: Path, out_folder: Path) -> list[Path]:
    out_folder.mkdir(parents=True, exist_ok=True)
    copied: list[Path] = []
    for source in sorted(
        source_folder.glob("*.gb"), key=lambda path: path.name.casefold()
    ):
        destination = out_folder / source.name
        shutil.copy2(source, destination)
        copied.append(destination)
    return copied


def _annotation_worker(
    in_folder: Path,
    ori_gb_folder: Path,
    reference_dir: Path,
    blast_dir: Path | None,
    pending_files: list[Path],
    threads: int,
    emit_log: LogEmitter,
) -> None:
    temp_folder = in_folder / "pga_temp"
    try:
        target_folder, temp_out = _prepare_workspace(in_folder, pending_files)
        config = AnnotationConfig(
            reference_dir=reference_dir,
            target_dir=target_folder,
            output_dir=temp_out,
            blast_dir=blast_dir,
            threads=threads,
        )
        def report_progress(completed: int, total: int, output_stem: str) -> None:
            print(f"Annotated: {completed}/{total} - {_clean_stem(output_stem)}")

        annotate(config, progress=report_progress)
        out_folder = in_folder / "pga_output"
        _copy_outputs(temp_out, out_folder)
        _fix_annotated_files(ori_gb_folder, out_folder, emit_log)
        emit_log(
            f"Annotation completed. {len(pending_files)} genomes reannotated.", "SUCCESS"
        )
    except _ANNOTATION_ERRORS as error:
        emit_log(f"Annotation failed: {error}", "ERROR")
    finally:
        shutil.rmtree(temp_folder, ignore_errors=True)


def _fix_only_worker(
    ori_gb_folder: Path, out_folder: Path, emit_log: LogEmitter
) -> None:
    try:
        fixed_count = _fix_annotated_files(ori_gb_folder, out_folder, emit_log)
        if fixed_count > 0:
            emit_log(
                f"Recovered {fixed_count} genome(s) merged into original GenBank files.",
                "SUCCESS",
            )
    except _ANNOTATION_ERRORS as error:
        emit_log(f"Annotation failed: {error}", "ERROR")


def _has_unfixed_outputs(out_folder: Path, ori_gb_folder: Path) -> bool:
    if not out_folder.exists():
        return False
    for annotated_file in out_folder.glob("*.gb"):
        original_stem = _clean_stem(annotated_file.stem)
        if not (ori_gb_folder / f"{original_stem}.gb.old").exists():
            return True
    return False


def _fix_annotated_files(
    ori_gb_folder: Path, out_folder: Path, emit_log: LogEmitter
) -> int:
    annotated_files: list[tuple[Path, str]] = []
    if out_folder.exists():
        for annotated_file in sorted(
            out_folder.glob("*.gb"), key=lambda path: path.name.casefold()
        ):
            original_stem = _clean_stem(annotated_file.stem)
            if (ori_gb_folder / f"{original_stem}.gb.old").exists():
                continue
            annotated_files.append((annotated_file, original_stem))

    total = len(annotated_files)
    if total == 0:
        emit_log("All genomes already fixed, skipping...", "INFO")
        return 0

    fixed_count = 0
    for index, (annotated_file, original_stem) in enumerate(annotated_files, start=1):
        original_file = ori_gb_folder / f"{original_stem}.gb"
        if fix_annotated_genbank(original_file, annotated_file, emit_log):
            fixed_count += 1
        if index % 100 == 0 or index == total:
            emit_log(f"Fixed: {index}/{total} - {original_stem}", "INFO")
    return fixed_count


def run_pga(in_folder, ori_gb_folder, clade, ref_folder=None, emit_log=None):
    if emit_log is None:
        emit_log = _default_emit_log

    in_folder = Path(in_folder)
    ori_gb_folder = Path(ori_gb_folder)
    out_folder = in_folder / "pga_output"

    if not _check_input_folder(in_folder, emit_log):
        return
    if not ori_gb_folder.is_dir():
        emit_log(f"Original GenBank folder does not exist: {ori_gb_folder}", "ERROR")
        return

    _recover_previous_temp(in_folder, out_folder, emit_log)

    pending_info = _get_pending_genomes(in_folder, ori_gb_folder, emit_log)
    if pending_info is None:
        return

    pending_files, _pending_stems, num_pending, num_total = pending_info
    if num_pending == 0:
        emit_log("All genomes have been annotated. Skipping annotation...", "SUCCESS")
        if _has_unfixed_outputs(out_folder, ori_gb_folder):
            thread = threading.Thread(
                target=_fix_only_worker,
                args=(ori_gb_folder, out_folder, emit_log),
                daemon=True,
            )
            thread.start()
        return

    emit_log(
        f"{num_pending}/{num_total} genomes will be reannotated using {clade} reference genomes",
        "INFO",
    )
    reference_dir = _resolve_reference_dir(clade, ref_folder, emit_log)
    if reference_dir is None:
        return
    blast_ok, blast_dir = _resolve_blast_dir(emit_log)
    if not blast_ok:
        return

    threads = _default_annotation_threads(len(pending_files))
    emit_log(f"Using {threads} annotation thread(s).", "INFO")

    thread = threading.Thread(
        target=_annotation_worker,
        args=(
            in_folder,
            ori_gb_folder,
            reference_dir,
            blast_dir,
            pending_files,
            threads,
            emit_log,
        ),
        daemon=True,
    )
    thread.start()


def fix_annotated_genbank(original_file, annotated_file, emit_log=None):
    if emit_log is None:
        emit_log = _default_emit_log

    original_file = Path(original_file)
    annotated_file = Path(annotated_file)

    if not original_file.exists():
        emit_log(f"Original file not found, skipping: {original_file.name}", "WARNING")
        return False

    try:
        with open(original_file, "r", encoding="utf-8") as f1:
            original_lines = f1.readlines()
        with open(annotated_file, "r", encoding="utf-8") as f2:
            annotated_lines = f2.readlines()

        original_first = original_lines[0]
        annotated_first = annotated_lines[0]

        original_parts = original_first.split()
        annotated_parts = annotated_first.split()

        spaces = re.findall(r"[ \t]+", original_first)

        new_parts = [
            original_parts[0],
            original_parts[1],
            original_parts[2],
            original_parts[3],
            annotated_parts[4],
            annotated_parts[5],
            annotated_parts[6],
            annotated_parts[7],
        ]

        new_first_line = new_parts[0]
        for i, space in enumerate(spaces):
            if i == 5:
                if new_parts[i] == "circular" and original_parts[i] == "linear":
                    space = space[:-2] if len(space) >= 2 else space
                elif new_parts[i] == "linear" and original_parts[i] == "circular":
                    space = space + "  "
            new_first_line += space + new_parts[i + 1]

        features_index = None
        for i, line in enumerate(original_lines):
            if line.startswith("FEATURES"):
                features_index = i
                break
        if features_index is None:
            raise ValueError("Original GenBank file has no FEATURES section")

        new_lines = [new_first_line + "\n"]
        new_lines.extend(original_lines[1:features_index])
        new_lines.extend(annotated_lines[1:])

        old_file = original_file.with_name(f"{original_file.name}.old")
        temp_file = original_file.with_name(f"{original_file.name}.tmp")
        try:
            with open(temp_file, "w", encoding="utf-8") as f:
                f.writelines(new_lines)
            original_file.replace(old_file)
            temp_file.replace(original_file)
        except OSError:
            if not original_file.exists() and old_file.exists():
                old_file.replace(original_file)
            raise
        finally:
            temp_file.unlink(missing_ok=True)

        return True
    except (OSError, IndexError, ValueError) as error:
        emit_log(f"Error processing {annotated_file.name}: {error!s}", "WARNING")
        return False

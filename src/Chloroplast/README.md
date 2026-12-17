# Chloroplast Genome Mining Module

## Overview

This module implements an automated, end-to-end bioinformatics pipeline for the retrieval, quality assessment, re-annotation, gene extraction, and deduplication of plant chloroplast genome sequences from the NCBI GenBank database. The pipeline is designed for large-scale comparative chloroplast genomics studies.

---

## Pipeline Architecture

```mermaid
flowchart TD
    A["1. Entrez Search & Download<br/>(download_gb_file.py)"] -->|"*.gb"| B["2. Pre-filtering<br/>(pre_filter_gb_file.py)"]
    B -->|"Retained *.gb"| C["3. Quality Control<br/>(quality_ctrl.py)"]
    C -->|"gb_info.csv"| D{Problematic?}
    D -->|"Yes"| E["4. Python PGA Re-annotation<br/>(call_pga.py + pga package)"]
    D -->|"No"| F["5. Get & Filter CDS<br/>(get_cds.py + filter_seq.py)"]
    E -->|".gb.old backup + fixed .gb"| F
    F -->|"length.csv + filtered *.fasta"| G["6. Species-level Selection<br/>(select_seq_by_acc.py)"]
    G -->|"optional"| H["TNRS Name Resolution<br/>(TNRS.py)"]
    H --> I["Final representative CDS set"]
    G --> I

    style A fill:#e1f5fe
    style B fill:#fff3e0
    style C fill:#fff3e0
    style E fill:#ffebee
    style F fill:#f3e5f5
    style G fill:#e8f5e9
    style H fill:#e8f5e9
    style I fill:#e8f5e9
```

---

## Workflow Stages

### Stage 1: Entrez Search & Batch Download (`download_gb_file.py`)

**Function**: Search NCBI for chloroplast genomes by taxon names and batch-download GenBank files.

| Feature            | Description                                                                                         |
| ------------------ | --------------------------------------------------------------------------------------------------- |
| Query construction | `taxon[Organism] AND (plastid OR chloroplast) AND SLEN range`, excluding mitochondrion/chromosome |
| Threading          | `ThreadPoolExecutor` with configurable thread count (default: 10)                                 |
| Rate limiting      | Minimum 0.34 s interval between consecutive requests                                                |
| Retry              | Up to 3 retries per accession with exponential backoff                                              |
| Resume             | Detects existing`.gb` files; skips already-downloaded accessions                                  |
| Integrity          | Validates`ORIGIN` section; deletes empty/invalid files                                            |

**Inputs**: Taxon names (one per line), email, date range (optional)

**Outputs**: `{accession}.gb` files, `accession_index.txt`, `error_downloaded_index.csv`

---

### Stage 2: Pre-filtering (`pre_filter_gb_file.py`)

**Function**: Remove low-quality or non-target genomes prior to downstream analysis.

**Rejection criteria**:

| Criterion                            | Action                            |
| ------------------------------------ | --------------------------------- |
| `KEYWORDS` contains `UNVERIFIED` | Reject → rename to`.unusable`  |
| `ORGANISM` contains `sp.`        | Reject (ambiguous identification) |
| `ORGANISM` contains `x`          | Reject (hybrid)                   |
| `DEFINITION` contains `shotgun` and neither `chloroplast` nor `plastid` | Reject → rename to`.unusable` |
| `DEFINITION` contains `unplaced-scaffold` and neither `chloroplast` nor `plastid` | Reject → rename to`.unusable` |

**Retention strategy**: For each taxon, retain at most `keep_latest` (default: 3) genomes, prioritized by:

1. Publication status (published > unpublished)
2. Number of annotated CDS features
3. Genome length
4. Submission date (newest first)

**Outputs**: Retained `.gb` files, `pre_filter.csv`

---

### Stage 3: Quality Control (`quality_ctrl.py`)

**Function**: Generate a quality report and flag problematic genomes.

**Metrics per genome**: `sequence_length`, `gene_count`, `CDS` (80-gene set), `tRNA`, `rRNA`, `unclear_bases`, `unclear_ratio`

**Flagging criteria**:

- CDS count < `cds_threshold` (default: 75)
- Ambiguity ratio > `ambig_threshold` (default: 0.1)

**Outputs**: `gb_info.csv`, `{accession}_reannotated.fasta` for flagged genomes

---

### Stage 4: Python PGA Re-annotation (`call_pga.py`)

**Function**: Re-annotate problematic genomes with the in-process Python annotation engine (`Chloroplast.pga`) using clade-specific reference sets. Only BLAST+ executables are required as an external dependency; they are resolved from `PATH` first and otherwise from the bundled `blast/` directory.

**Workflow**:

1. Identify pending genomes (skip already-annotated)
2. Copy pending FASTA to a temporary workspace
3. Call `pga.annotate()` with bundled reference genomes (Angiosperms / Gymnosperms) or a user-defined reference directory
4. Copy annotated records to `pga_output/`
5. Merge new FEATURES + ORIGIN into original GenBank files
6. Backup originals as `.gb.old`

**Concurrency and responsiveness**:

| Setting                     | Value / Behaviour                                                                                            |
| --------------------------- | ------------------------------------------------------------------------------------------------------------ |
| Concurrent targets          | `max(1, min(cpu_count, pending_count, 3))` — capped by `MAX_ANNOTATION_THREADS`                               |
| BLAST workers per target    | 4 when the CPU has at least 4 logical processors, otherwise 1 (`SINGLE_TARGET_BLAST_WORKERS`)                 |
| Effective ceiling           | 3 targets × 4 BLAST+ processes = 12 concurrent BLAST+ processes on a 12-core machine                          |
| BLAST+ process priority     | `BELOW_NORMAL_PRIORITY_CLASS` on Windows so the GUI thread keeps CPU headroom                                 |
| UI threading                | `BackendController.run_pga` runs the workflow in a daemon thread, keeping the Qt event loop responsive        |

**Progress reporting**: after each target finishes, `Annotated: {completed}/{total} - {accession}` is printed to stdout (plain text, no level tag, no InfoBar). Because the GUI redirects `sys.stdout` to the Console panel, these lines appear there as ordinary output. A final `Annotation completed` line is emitted through the normal logging channel.

**Key features**: Incremental (skips completed), graceful recovery from interruptions, per-target progress output. All biological annotation details live in `src/Chloroplast/pga/`.

---

### Stage 5: Get & Filter CDS (`get_cds.py` + `filter_seq.py`)

**Function**: Extract plastid CDS/rRNA genes and filter by reference length.

**Extraction** (`get_cds.py`):

- Maps features to the standard 80 plastid gene set (`PPA_80_CDS`)
- Handles split features, reverse-complement strands, alternative gene names
- Outputs one FASTA per gene + `cds_num.csv` + `length.csv`

**Filtering** (`filter_seq.py`):

$$
L_{\min} = \alpha \times L_{\text{ref}} \qquad L_{\max} = \beta \times L_{\text{ref}}
$$

Default: $\alpha = 0.5$, $\beta = 2.0$. Reference tables: `ANG_REF_LEN` (angiosperms) or `GYM_REF_LEN` (gymnosperms).

**UI integration**: Both steps are merged into a single "Get & Filter CDS" action. The intermediate extraction folder is automatically cleaned up after filtering.

**Outputs**: Filtered `{gene}.fasta` files, `length.csv`

---

### Stage 6: Species-level Selection (`select_seq_by_acc.py`)

**Function**: Select one representative chloroplast genome per species based on maximum cumulative CDS length.

**Selection criterion**: For each species, retain the accession with the greatest total CDS length.

**TNRS Name Resolution** (optional):

When enabled, organism names are standardized via the TNRS API before selection. Matches resolved only to genus level (`Accepted_name_rank == "genus"`, e.g. "Vitis sp.") are excluded by default (toggleable via the "Remove genus rank" checkbox), as they cannot support species-level representative selection. Genus-level exclusion is governed solely by this switch (TNRS-enabled only); no other unconditional/hidden genus filtering is applied.

```mermaid
flowchart LR
    A["organism.csv"] --> B["TNRS_cached()<br/>batch 5000/request"]
    B --> C{"All batches<br/>succeed?"}
    C -->|"Yes"| D["Accepted_name mapping<br/>score >= accuracy<br/>& status Accepted/Synonym<br/>& rank != genus"]
    C -->|"No"| E["Abort; cache preserved<br/>re-run retries failed batches"]
    D --> F["Not resolved → excluded"]
    F --> G["keep_longest per species"]
```

| Parameter        | Description                                                                    |
| ---------------- | ------------------------------------------------------------------------------ |
| Sources          | `wcvp` (Kew WCVP) and/or `wfo` (World Flora Online); at least one required |
| Accuracy         | Minimum Overall_score threshold (default: 0.9)                                 |
| Taxonomic status | Only `Accepted` or `Synonym` matches are kept; other statuses (e.g. `No opinion`, `Unresolved`) or missing status are excluded |
| Taxonomic rank | Exclude matches resolved only to genus rank (e.g. `Vitis sp.`); on by default, configurable via the "Remove genus rank" checkbox |
| Batching         | 5000 names per API request; per-batch CSV cache in`tnrs_cache/`              |
| Retry            | 3 attempts per batch (pass 1) + 3 attempts (pass 2); all-fail → abort         |
| Cache validation | SHA-256 of (names + sources + accuracy); input change → auto-clear            |

**Outputs**: Representative CDS FASTA files (header: `{species_name}`), `organism.csv`, and `selected_sequences.csv` — one row per species with its representative accession (all genes come from the same accession) and a comma-separated list of missing genes (empty when the species has every gene).

---

## Reference Data

| Resource        | Description                                                                 |
| --------------- | --------------------------------------------------------------------------- |
| `PPA_80_CDS`  | Standard 80 plastid gene name mapping (alternative names → standard names) |
| `ANG_REF_LEN` | Reference CDS lengths for angiosperm plastid genes                          |
| `GYM_REF_LEN` | Reference CDS lengths for gymnosperm plastid genes                          |
| `pga/reference/angiosperms` | Bundled angiosperm reference GenBank used by the PGA engine |
| `pga/reference/gymnosperms` | Bundled gymnosperm reference GenBank used by the PGA engine |

---

## Dependencies

- Python >= 3.12
- `biopython` — sequence file I/O
- `pandas` — tabular data processing
- `pga` (built-in Python package) — chloroplast genome re-annotation engine
- BLAST+ — required external executables (`blastn`, `tblastn`, `makeblastdb`); resolved from `PATH` first, otherwise from the bundled `blast/` directory (installable via the "Install BLAST+" button)
- TNRS API (`https://tnrsapi.xyz`) — online name resolution (no local dependency)

---

## Authors

Yuxuan Wang, Ruijing Cheng, Xiaoting Xu

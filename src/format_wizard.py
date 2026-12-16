import traceback
from pathlib import Path

import pandas as pd
from Bio import AlignIO, SeqIO, SeqRecord
from Bio.Seq import Seq


def check_inpath_validity(path):
    """check if an input path is valid (an existing path except shortcuts and .result files)
    ----------
    Parameters
    - path - the path whose validity is to be checked
    -------
    Returns
    True if path is valid
    False if path is NOT valid"""
    if not isinstance(path, str):  # invalid input: value type
        return False
    if path.endswith(".lnk"):
        return False  # do nothing with shortcut files
    # if path.endswith('.result'):  # any folder or file endswith .result will not be loaded
    #     return False
    if not Path(path).exists():  # invalid input: no such path
        return False
    return True


def check_outpath_validity(path):
    """check if an output path is valid (an existing folder except shortcuts)
    ----------
    Parameters
    - path - the path whose validity is to be checked
    -------
    Returns
    True if path is valid
    False if path is NOT valid"""
    if not isinstance(path, str):
        return False
    if path.endswith(".lnk"):
        return False  # do nothing with shortcut files
    path_obj = Path(path)
    if not path_obj.exists():  # invalid input: no such path
        return False
    if not path_obj.is_dir():
        return False  # must be an existing folder
    return True


def create_folder(path):
    """create a new folder if one with the same name hasn't been created.
    ----------
    Parameters
    - path - the path of the folder to be created
    -------
    Returns
    - path - if folder is created
    0 - if not
    -1 if illegal characters are in the path"""
    try:
        path_obj = Path(path)
        if not path_obj.exists():
            path_obj.mkdir()
            return path
        else:
            return 0
    except (OSError, ValueError, TypeError):
        return -1


def get_file_handles(in_path):
    """in_path could be a file/folder, a list of files/folders or a list of both
    Therefore, there is need to consider each condition and get all file handles
    ----------
    Parameters
    - in_path - the input file(s) and folder(s). could be a list or a string.
    -------
    Returns
    - file_handles - all file handles in a list"""
    # STEP 1: if in_path is not a list, then make it a list
    if not isinstance(in_path, list):
        in_path = [in_path]

    # STEP 2: for all elements in the given list, decide whether it's a file or a folder:
    abs_handles = {}  # in case duplicates but in different forms like abs/relative
    file_handles = []  # result, returned value
    for file_path in in_path:
        if not check_inpath_validity(file_path):
            continue
        # substep 1 : if an element is a file, add the file to result
        file_path_obj = Path(file_path)
        if file_path_obj.is_file():
            file_handles.append(file_path)
        # substep 2 : if an element is a folder, get files directly in the folder
        else:  # is a folder
            file_handles += [
                str(file)
                for file in file_path_obj.iterdir()
                if (file.is_file() and not file.name.endswith(".lnk"))
            ]  # exclude shortcut

    # STEP 3: replace reverse slash, remove duplicates and sort
    file_handles = list(map(lambda x: x.replace("\\", "/"), file_handles))
    for handle in file_handles:
        abs_handles.setdefault(str(Path(handle).absolute()), [])
        abs_handles[str(Path(handle).absolute())].append(handle)
    file_handles = []
    for handle_list in abs_handles.values():
        min_len = min(list(map(lambda x: len(x), handle_list)))
        for handle in handle_list:
            if len(handle) == min_len:
                file_handles.append(handle)
                break
    file_handles.sort()
    file_handles = [
        x for x in file_handles if x.split(".")[-1] in ["fasta", "fas", "fa"]
    ]

    return file_handles


def filter_by_length(in_path, out_path="./"):
    """filter fasta file(s) to keep only the longest sequence for each taxon
    When multiple files are input, do filtering for each file.
    ----------
    Parameters
    - in_path - the input file(s) and folder(s). could be a list or a string.
    - out_path - destination folder of output, where log files and result will be written.
    -------
    Returns
    -written_lengths - a list of number of sequences written (for each file)"""
    # STEP 1: get ready: check paths and create folders, make list of inputs
    file_handles = get_file_handles(in_path)
    if not check_outpath_validity(out_path):
        return []  # write nothing if output folder is invalid
    written_lengths = []  # to store the number of records written, returned value

    # STEP 2: for each file in the list, for each taxon,
    # keep information of records with the longest sequence using dictionary
    for in_file in file_handles:
        longest_records = {}
        record_iter = SeqIO.parse(in_file, "fasta")
        for record in record_iter:
            if len(record.description.split("|")) == 1:
                taxon_name = record.description
            else:
                taxon_name = record.description.split("|")[1]
            longest_records.setdefault(taxon_name, SeqRecord.SeqRecord(Seq("")))
            current_seq = longest_records[taxon_name].seq
            if current_seq is None or len(record.seq) > len(current_seq):
                longest_records[taxon_name] = record

        # STEP 3: write a csv file to store the detailed information of kept records
        temp_output_folder = Path(out_path) / "filtered.result"
        create_folder(temp_output_folder)
        cols = ["taxon name", "description"]
        logs = []  # kept records, used to create a dataframe and write to csv
        for (
            key,
            value,
        ) in longest_records.items():  # key:taxon_name, value:record itself
            logs.append([key, value.description])
        df = pd.DataFrame(logs, columns=cols)
        df.to_csv(
            temp_output_folder / (Path(in_file).stem + "_kept_records.csv"), index=False
        )

        # STEP 4: write a fasta file to store only name and sequence of kept records
        out_file = temp_output_folder / Path(in_file).name
        for taxon_name in longest_records.keys():  # avoid unwanted output
            longest_records[taxon_name].name = ""
            longest_records[taxon_name].id = taxon_name.strip()
            longest_records[taxon_name].description = ""
        written_lengths.append(SeqIO.write(longest_records.values(), out_file, "fasta"))

    return written_lengths  # if no file is written, return value is an empty list


def fas2phy(in_path, out_path="./"):
    """convert fasta file to phylip file.
    When multiple files are input, do transformation for each file.
    (If a fasta is an unaligned collection of sequences, nothing will be done.
    If a fasta is an empty fasta, write an empty file accordingly.)
    ----------
    Parameters
    - in_path - the input file(s) and folder(s). could be a list or a string.
    - out_path - destination folder of output, where log files and result will be written.
    -------
    Returns
    - written_results - a list of pair [species_number, sequence_length]
        where species_number is the number of species in a fasta
        and sequence length is the length of sequences in this fasta"""
    file_handles = get_file_handles(in_path)
    if not check_outpath_validity(out_path):
        return []

    out_path = Path(out_path) / "phylip"
    create_folder(out_path)
    written_results = []

    for in_file in file_handles:
        filename = Path(in_file).stem + ".phy"
        out_file = out_path / filename

        try:
            alignments = AlignIO.parse(in_file, "fasta")
            alignments = list(alignments)

            if not alignments:
                print(f"NOTE: {in_file} is empty or invalid, skipping...")
                continue

            for alignment in alignments:
                seq_lengths = set(len(record.seq) for record in alignment)
                if len(seq_lengths) > 1:
                    print(f"NOTE: {in_file} is not aligned, skipping...")
                    continue

                with open(out_file, "w") as f:
                    n_taxa = len(alignment)
                    seq_len = len(alignment[0].seq)
                    f.write(f" {n_taxa}  {seq_len}\n")

                    for record in alignment:
                        taxon_name = record.description.replace(" ", "_")
                        f.write(f"{taxon_name} {record.seq}\n")

                written_results.append([n_taxa, seq_len])
                print(f"Phylip file written to {out_file}")
        except (OSError, ValueError, IndexError, KeyError) as e:
            print(f"Error converting {in_file}: {e}")

    return written_results


def taxon_completion(in_path, out_path="./"):
    """Complete fasta files where there are missing records
    ----------
    Parameters
    - in_path - the input file(s) and folder(s). could be a list or a string.
    - out_path - destination folder of output, where log files and result will be written.
    -------
    Returns
    - missing_records - a dictionary of {'input file name': [missing taxa]}"""

    # STEP 0: check validity of in_path and out_path, get legal input handles
    file_handles = get_file_handles(in_path)
    if not check_outpath_validity(out_path):
        return {}  # write nothing if output folder is invalid
    out_path = Path(out_path) / "completion"
    create_folder(out_path)
    present_records = {}  # to store the missing taxon for each gene
    missing_records = {}  # the '-'-completed taxa
    sequence_lengths = {}  # to store the lengths of sequences, -1 for varied length

    # STEP 1: create a list of all taxa(descriptions) in input files
    total_taxa = []
    for in_file in file_handles:
        file_basename = Path(in_file).stem
        record_iter = SeqIO.parse(in_file, "fasta")
        recorded_length = list(set([len(record.seq) for record in record_iter]))
        if len(recorded_length) == 1:  # aligned or same-length sequences:
            sequence_lengths.setdefault(file_basename, recorded_length[0])
        elif len(recorded_length) == 0:  # 0 means no records
            sequence_lengths.setdefault(file_basename, 0)
        else:  # not 0/1 means differ in length,
            sequence_lengths.setdefault(file_basename, -1)
        record_iter = SeqIO.parse(in_file, "fasta")
        recorded_taxa = [record.description for record in record_iter]
        present_records.setdefault(file_basename, recorded_taxa)  # recorded taxa
        total_taxa += recorded_taxa
    total_taxa = list(set(total_taxa))  # remove duplicates
    total_taxa.sort()

    # STEP 2: copy source files to out_path, deduplicating by description
    dedup_stats = {}
    for in_file in file_handles:
        try:
            records = list(SeqIO.parse(in_file, "fasta"))
            seen = set()
            unique_records = []
            dup_count = 0
            for rec in records:
                if rec.description not in seen:
                    seen.add(rec.description)
                    unique_records.append(rec)
                else:
                    dup_count += 1
            SeqIO.write(unique_records, out_path / Path(in_file).name, "fasta")
            if dup_count > 0:
                dedup_stats[Path(in_file).name] = dup_count
                print(f"Deduplicated {dup_count} duplicate(s) in {Path(in_file).name}")
        except IOError as e:
            print("Unable to copy file. %s" % e)
        except (ValueError, TypeError, KeyError):
            print("Unexpected error:", traceback.format_exc())

    # STEP 3: append '-'s to the end of these copied files if a marker is not present
    for in_file in file_handles:
        file_basename = Path(in_file).stem
        recorded_taxa = present_records[file_basename]
        missing_records.setdefault(
            file_basename, [taxon for taxon in total_taxa if taxon not in recorded_taxa]
        )
        unrecorded_taxa = missing_records[file_basename]
        recorded_length = sequence_lengths[file_basename]
        # condition 1: if file is aligned, then add equivalent amount of - to keep them aligned
        if recorded_length > 0:
            f = open(out_path / Path(in_file).name, "a")
            for taxon in unrecorded_taxa:
                f.write(f"\n>{taxon}\n{'-' * recorded_length}")
            f.close()
        # condition 2: this indicates that this file contains nothing, thus ignore it
        elif recorded_length == 0:
            try:
                (out_path / Path(in_file).name).unlink()
            except OSError:
                pass
            finally:
                pass  # 原意是跳过本次循环，但 finally 中不能 continue，改为空语句
        # condition 3: if file is not aligned, then for each gap, only three - will be added
        else:
            f = open(out_path / Path(in_file).name, "a")
            for taxon in unrecorded_taxa:
                f.write(f"\n>{taxon}\n{'-' * 3}")
            f.close()

    # STEP 4: write added records to log file
    f = open(out_path / "completion.log", "w")
    f.write("Appended taxon for each fasta file are listed below:\n")
    for key, value in missing_records.items():
        value.sort()  # order the result
        f.write(f"{key}:  {', '.join([name for name in value])}\n")
    f.close()
    print(f"Completion log written to {out_path / 'completion.log'}")

    return missing_records  # {marker: [missing taxa]}


def concat(in_path, out_path="./", filename="concat.fasta"):
    """
    Concatenate different fasta files according to taxon name,
        to link sequences from different files together.
    ----------
    Parameters
    - in_path - the input file(s) and folder(s). could be a list or a string.
        DESCRIPTION.
    - out_path - destination folder of output, where log files and result will be written.
    - filename - the name of concatenated file and the file name in provided cfg file
    -------
    Returns
    - marker_record - the start and end position of each marker"""
    # STEP 0: check validity of in_path and out_path, get legal input handles
    file_handles = get_file_handles(in_path)
    if not check_outpath_validity(out_path):
        return {}  # write nothing if output folder is invalid
    out_path = Path(out_path) / "concat"
    create_folder(out_path)

    # STEP 1: check whether there is a 'marker gap' for all taxa and whether same length
    # substep 1: collect all taxa from input files
    all_taxa = []
    for in_file in file_handles:
        record_iter = SeqIO.parse(in_file, "fasta")
        all_taxa += [record.description for record in record_iter]
        record_iter = SeqIO.parse(in_file, "fasta")
        gene_length = [len(record.seq) for record in record_iter]
        if len(list(set(gene_length))) > 1:
            return {}  # markers with same length required

    # substep2: test missing taxon
    all_taxa = list(set(all_taxa))
    for in_file in file_handles:
        record_iter = SeqIO.parse(in_file, "fasta")
        num_of_taxa = len([record for record in record_iter])
        if len(all_taxa) != num_of_taxa:
            return {}  # cannot concat when there is missing taxon

    # STEP 2: concat all sequences using 'description' as symbol, write concat result
    concat_result = {}  # {record.description: record}
    marker_record = {}  # {marker: position} where position: [start, end]
    for in_file in file_handles:
        marker_record.setdefault("total_length", 0)
        marker_name = Path(in_file).stem
        marker_record.setdefault(marker_name, [])
        record_iter = SeqIO.parse(in_file, "fasta")
        for record in record_iter:
            concat_result.setdefault(
                record.description,
                SeqRecord.SeqRecord(Seq(""), id=record.id, description=""),
            )
            concat_result[record.description].seq += record.seq
            if marker_record[marker_name] == []:
                length = len(record.seq)
                marker_record[marker_name] = [
                    marker_record["total_length"] + 1,
                    marker_record["total_length"] + length,
                ]
                marker_record["total_length"] += length
    marker_record.pop("total_length", None)

    SeqIO.write(concat_result.values(), out_path / filename, "fasta")
    print(f"Concatenated file written to {out_path / filename}")
    # STEP 3: prepare log and cfg file to record gene positions
    cfg_filename = Path(filename).stem
    header = f"""## ALIGNMENT FILE ##
alignment = {cfg_filename}.phy;

## BRANCHLENGTHS: linked | unlinked ##
branchlengths = linked;

## MODELS OF EVOLUTION: all | allx | mrbayes | beast | gamma | gammai | <list> ##
models = GTR, GTR+G, GTR+I+G;

# MODEL SELECTION: AIC | AICc | BIC #
model_selection = aicc;

## DATA BLOCKS: see manual for how to define ##
[data_blocks]
"""

    tail = """
## SCHEMES, search: all | user | greedy | rcluster | rclusterf | kmeans ##
[schemes]
search = greedy;"""

    body = ""
    for key, value in marker_record.items():
        if value == []:
            continue
        for i in range(3):
            body += rf"{key}_pos{i + 1} = {i + value[0]}-{value[1]}\3;" + "\n"
    cfg = header + body + tail
    f = open(out_path / f"{cfg_filename}.cfg", "w")
    f.write(cfg)
    f.close()
    print(f"Config file written to {out_path / f'{cfg_filename}.cfg'}")

    part_content = ""
    for key, value in marker_record.items():
        if value == []:
            continue
        part_content += f"DNA, {key.replace('trim_msa_', '')} = {value[0]}-{value[1]}\n"

    f = open(out_path / "part.txt", "w")
    f.write(part_content)
    f.close()
    print(f"Part file written to {out_path / 'part.txt'}")

    return marker_record

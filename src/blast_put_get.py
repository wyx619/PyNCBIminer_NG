import re
import socket
import ssl
import time
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import numpy as np
import pandas as pd
from Bio import SeqIO

from main_utils import get_query_accession


def _urlopen_with_retry(request, max_retries=3, delay=5, timeout=None):
    """urlopen with retry on transient SSL/network errors."""
    for attempt in range(max_retries):
        try:
            return urlopen(request, timeout=timeout)
        except (ssl.SSLError, ConnectionResetError, OSError) as e:
            if attempt < max_retries - 1:
                print(
                    f"Network error (attempt {attempt + 1}/{max_retries}): {e}. Retrying in {delay}s..."
                )
                time.sleep(delay)
            else:
                raise


def _parse_qblast_ref_page(handle):
    """Extract a tuple of RID, RTOE from the 'please wait' page (PRIVATE).

    The NCBI FAQ pages use TOE for 'Time of Execution', so RTOE is probably
    'Request Time of Execution' and RID would be 'Request Identifier'.
    """
    s = handle.read().decode()
    i = s.find("RID =")
    if i == -1:
        rid = None
    else:
        j = s.find("\n", i)
        rid = s[i + len("RID =") : j].strip()

    i = s.find("RTOE =")
    if i == -1:
        rtoe = None
    else:
        j = s.find("\n", i)
        rtoe = s[i + len("RTOE =") : j].strip()

    if not rid and not rtoe:
        # Can we reliably extract the error message from the HTML page?
        # e.g.  "Message ID#24 Error: Failed to read the Blast query:
        #       Nucleotide FASTA provided for protein sequence"
        # or    "Message ID#32 Error: Query contains no data: Query
        #       contains no sequence data"
        #
        # This used to occur inside a <div class="error msInf"> entry:
        i = s.find('<div class="error msInf">')
        if i != -1:
            msg = s[i + len('<div class="error msInf">') :].strip()
            msg = msg.split("</div>", 1)[0].split("\n", 1)[0].strip()
            if msg:
                raise ValueError("Error message from NCBI: %s" % msg)
        # In spring 2010 the markup was like this:
        i = s.find('<p class="error">')
        if i != -1:
            msg = s[i + len('<p class="error">') :].strip()
            msg = msg.split("</p>", 1)[0].split("\n", 1)[0].strip()
            if msg:
                raise ValueError("Error message from NCBI: %s" % msg)
        # Generic search based on the way the error messages start:
        i = s.find("Message ID#")
        if i != -1:
            # Break the message at the first HTML tag
            msg = s[i:].split("<", 1)[0].split("\n", 1)[0].strip()
            raise ValueError("Error message from NCBI: %s" % msg)
        # We didn't recognise the error layout :(
        # print(s)
        raise ValueError(
            "No RID and no RTOE found in the 'please wait' page, "
            "there was probably an error in your request but we "
            "could not extract a helpful error message."
        )
    elif not rid:
        # Can this happen?
        raise ValueError(
            "No RID found in the 'please wait' page. (although RTOE = %r)" % rtoe
        )
    elif not rtoe:
        # Can this happen?
        raise ValueError(
            "No RTOE found in the 'please wait' page. (although RID = %r)" % rid
        )

    try:
        return rid, int(rtoe)
    except ValueError:
        raise ValueError(
            "A non-integer RTOE found in the 'please wait' page, %r" % rtoe
        ) from None


def put_blast_requests(url_base, message, header):
    request = Request(url_base, message, headers=header)
    handle = _urlopen_with_retry(request, timeout=60)
    print("Parsing BLAST ref page...")
    rid, rtoe = _parse_qblast_ref_page(handle)  # get rid and rtoe
    return rid, rtoe


def put_blast(
    wd,
    queries_path=None,
    program="blastn",
    database="nt",
    url_base="https://blast.ncbi.nlm.nih.gov/Blast.cgi",
    entrez_query="(none)",
    expect=10.0,
    gapcosts="2 1",
    alignments=1000,
    word_size=7,
    nucl_reward=1,
    nucl_penalty=-1,
    table="blast_summary.txt",
    stop_flag=None,
):
    """
    Format the "Put" command, send search requests to NCBI, get RID and RTOE
    RTOE is probably 'Request Time of Execution' and RID would be 'Request Identifier'
    """
    if queries_path is None:
        raise ValueError("queries_path is required to submit BLAST queries")

    if (Path(wd) / Path(table)).exists():
        sum_table = pd.read_table(
            Path(wd) / Path(table), sep="\t", engine="python", dtype=str
        )
        sum_table = sum_table.fillna("")
    else:
        # queries = AlignIO.read(Path(queries_path), "fasta")
        # sum_mat = np.zeros((len(queries), 14), dtype=str)
        # sum_table = pd.DataFrame(sum_mat, columns=["ID", "Description", "Sequence", "Sequence_length",
        #                                            "Missing_left", "Missing_right", "Message_put", "Time_put", "RID",
        #                                            "RTOE", "Message_get", "Time_get", "Status", "Query"], dtype=str)

        queries = SeqIO.to_dict(
            SeqIO.parse(Path(queries_path), "fasta"), key_function=get_query_accession
        )
        column_list = [
            "ID",
            "Description",
            "Sequence",
            "Sequence_length",
            "Message_put",
            "Time_put",
            "RID",
            "RTOE",
            "Message_get",
            "Time_get",
            "Status",
            "Query",
        ]
        sum_mat = np.zeros((len(queries), len(column_list)), dtype=str)
        sum_table = pd.DataFrame(sum_mat, columns=column_list, dtype=str)

        for i, key in enumerate(queries.keys()):
            sum_table.loc[i, "ID"] = key
            sum_table.loc[i, "Description"] = queries[key].description
            sum_table.loc[i, "Sequence"] = str(queries[key].seq.upper())
            sum_table.loc[i, "Sequence_length"] = str(len(sum_table.loc[i, "Sequence"]))

        for index in sum_table.index:
            sequence = sum_table.loc[index, "Sequence"]
            parameters = [
                ("HITLIST_SIZE", alignments),
                ("DATABASE", database),
                ("ENTREZ_QUERY", entrez_query),
                ("EXPECT", expect),
                ("GAPCOSTS", gapcosts),
                ("NUCL_PENALTY", nucl_penalty),
                ("NUCL_REWARD", nucl_reward),
                ("PROGRAM", program),
                ("QUERY", sequence),
                ("WORD_SIZE", word_size),
                ("CMD", "Put"),
            ]
            query = [x for x in parameters if x[1] is not None]
            message = urlencode(query)
            sum_table.loc[index, "Message_put"] = message
        sum_table.to_csv(
            Path(wd) / Path(table), index=False, sep="\t"
        )  # save parameters
        print("Information of initial query saved in %s" % table)

    indices = sum_table[sum_table["RID"] == ""].index
    while len(indices) > 0:
        if stop_flag and stop_flag.is_set():
            return
        for n in range(len(indices)):
            try:
                index = indices[n]
                message = sum_table.loc[index, "Message_put"]
                message = message.encode()
                print("Try submitting Query %s..." % sum_table.loc[index, "ID"])
                rid, rtoe = put_blast_requests(
                    url_base, message, {"User-Agent": "BiopythonClient"}
                )
                sum_table.loc[index, "Time_put"] = str(time.time())
                sum_table.loc[index, "RID"] = rid
                sum_table.loc[index, "RTOE"] = str(rtoe)
                sum_table.to_csv(Path(wd) / Path(table), index=False, sep="\t")
                print(
                    "Query %s submitted, RID = %s, RTOE = %s"
                    % (sum_table.loc[index, "ID"], rid, rtoe)
                )
            except socket.timeout:
                print(
                    "Time out, try submitting Query %s again..."
                    % sum_table.loc[index, "ID"]
                )
            except (OSError, ValueError) as result:
                print(result)
        indices = sum_table[sum_table["RID"] == ""].index
    print("All queries submitted!")


def get_blast_results(url_base, message, header):
    request = Request(url_base, message, headers=header)
    handle = _urlopen_with_retry(request, timeout=600)  # time-consuming
    print("Decoding results...")
    results = (
        handle.read().decode()
    )  # tabular is fast to decode, but other formats take more time
    return results


def get_blast(
    wd,
    url_base="https://blast.ncbi.nlm.nih.gov/Blast.cgi",
    alignments=1000,
    format_type="XML",
    table="blast_summary.txt",
    stop_flag=None,
):
    """
    Format the "Get" command, get the formatted results from put_blast
    :param wd: the directory where blast_summary.txt file is saved
    :param format_type: report type, XML is the default.
    :param alignments:
    :param url_base:
    :param table:
    :return:
    """

    # Parameters taken from http://www.ncbi.nlm.nih.gov/BLAST/Doc/node6.html on 9 July 2007
    # new website: https://ncbi.github.io/blast-cloud/dev/api.html (2023/06/12)

    sum_table = pd.read_table(
        Path(wd) / Path(table), sep="\t", engine="python", dtype=str
    )
    sum_table = sum_table.fillna("")

    for index in sum_table.index:
        rid = sum_table.loc[index, "RID"]
        parameters = [
            ("HITLIST_SIZE", alignments),
            ("FORMAT_TYPE", format_type),
            ("RID", rid),
            ("CMD", "Get"),
        ]
        query = [x for x in parameters if x[1] is not None]
        message = urlencode(query)
        sum_table.loc[index, "Message_get"] = message

    previous = 0
    delay = 20  # seconds
    indices = sum_table[sum_table["Status"] != "Successful"].index
    while len(indices) > 0:
        if stop_flag and stop_flag.is_set():
            return False
        for n in range(len(indices)):
            index = indices[n]
            # If the waiting time has exceeded 24 hours, try submitting query again.
            time_put = float(sum_table.loc[index, "Time_put"])
            if time.time() - time_put > 86400:  # 24 h
                sum_table.loc[index, "RID"] = ""
                sum_table.loc[index, "RTOE"] = ""
                sum_table.loc[index, "Message_get"] = ""
                sum_table.loc[index, "Time_get"] = ""
                sum_table.loc[index, "Status"] = ""
                sum_table.loc[index, "Query"] = ""
                sum_table.to_csv(Path(wd) / Path(table), index=False, sep="\t")
                print(
                    "The waiting time has exceeded 24 hours, try submitting query %s again..."
                    % sum_table.loc[index, "ID"]
                )
                return False
            try:
                current = time.time()
                wait = previous + delay - current
                if wait > 0:
                    print("Waiting for %.2f seconds..." % wait)
                    time.sleep(wait)
                    previous = current + wait
                else:
                    previous = current

                # delay by at least 60 seconds only if running the request against the public NCBI API
                # ua = UserAgent()
                # header = {"User-Agent": ua.random}

                message = sum_table.loc[index, "Message_get"]
                message = message.encode()
                print(
                    "Contacting the server to get results for %s..."
                    % sum_table.loc[index, "RID"]
                )
                # results = get_blast_results(url_base, message, header)
                results = get_blast_results(
                    url_base, message, {"User-Agent": "BiopythonClient"}
                )

                # Can see an "\n\n" page while results are in progress,
                # if so just wait a bit longer...
                if results == "\n\n":
                    print("Results are not ready yet!")  # todo: print this information
                    continue
                if format_type != "XML":
                    # todo: XML results don't have the Status tag when finished
                    if "Status=" not in results:
                        print("Status is not found in results!")
                        continue
                    i = results.index("Status=")
                    j = results.index("\n", i)
                    status = results[i + len("Status=") : j].strip()
                    if status.upper() == "READY":
                        print("Writing results...")
                        with open(
                            Path(wd)
                            / Path(sum_table.loc[index, "RID"] + "_Tabular.txt"),
                            "w",
                        ) as fw:
                            fw.write(results)
                        print(
                            "Results saved in %s_Tabular.txt"
                            % sum_table.loc[index, "RID"]
                        )
                        sum_table.loc[index, "Status"] = "Successful"
                        sum_table.loc[index, "Time_get"] = str(time.time())
                        sum_table.to_csv(
                            Path(wd) / Path("blast_summary.txt"), index=False, sep="\t"
                        )
                        # todo: sometimes the results are not completely downloaded
                        # for example: IncompleteRead(306872 bytes read)
                    else:
                        print("Results are not ready yet!")
                else:
                    if results.find("</BlastOutput>") == -1:
                        continue
                        # IncompleteRead

                    else:
                        if results.find("<Hit>") == -1:
                            sum_table.loc[index, "RID"] = ""
                            sum_table.loc[index, "RTOE"] = ""
                            sum_table.loc[index, "Message_get"] = ""
                            sum_table.loc[index, "Time_get"] = ""
                            sum_table.loc[index, "Status"] = ""
                            sum_table.loc[index, "Query"] = ""
                            sum_table.to_csv(
                                Path(wd) / Path(table), index=False, sep="\t"
                            )
                            print(
                                "The results are invalid, try submitting query %s again..."
                                % sum_table.loc[index, "ID"]
                            )
                            return False
                        with open(
                            Path(wd) / Path(sum_table.loc[index, "RID"] + "_XML.txt"),
                            "w",
                        ) as fw:
                            fw.write(results)
                            # todo: IncompleteRead(1347250 bytes read)
                        print(
                            "Results saved in %s_XML.txt" % sum_table.loc[index, "RID"]
                        )
                        sum_table.loc[index, "Status"] = "Successful"
                        sum_table.loc[index, "Time_get"] = str(time.time())
                        find_query = re.compile(
                            "<BlastOutput_query-ID>(.*?)</BlastOutput_query-ID>"
                        )
                        query = re.findall(find_query, results)[0]
                        sum_table.loc[index, "Query"] = query
                        sum_table.to_csv(Path(wd) / Path(table), index=False, sep="\t")

            except socket.timeout:
                print(
                    "Time out, try contacting the server to get results for %s again..."
                    % sum_table.loc[index, "RID"]
                )
            except (OSError, ValueError, KeyError, IndexError) as result:
                print(
                    "Error: %s, try contacting the server to get results for %s again..."
                    % (result, sum_table.loc[index, "RID"])
                )
        indices = sum_table[sum_table["Status"] != "Successful"].index
        if len(indices) == 1:
            # Wasn't a quick return, must wait at least a minute
            delay = 80
        elif len(indices) == 2:
            delay = 40
    print("All BLAST results saved!")
    return True


def blast_put_get_main(
    wd,
    queries_path,
    entrez_query,
    alignments,
    expect,
    gapcosts,
    word_size,
    nucl_reward,
    nucl_penalty,
    stop_flag=None,
):
    while True:
        if stop_flag and stop_flag.is_set():
            return
        put_blast(
            wd=wd,
            queries_path=queries_path,
            entrez_query=entrez_query,
            alignments=alignments,
            expect=expect,
            gapcosts=gapcosts,
            word_size=word_size,
            nucl_reward=nucl_reward,
            nucl_penalty=nucl_penalty,
            stop_flag=stop_flag,
        )
        if stop_flag and stop_flag.is_set():
            return
        finished = get_blast(wd=wd, alignments=alignments, stop_flag=stop_flag)
        if finished:
            break
        else:
            pass

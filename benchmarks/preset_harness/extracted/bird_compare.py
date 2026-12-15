# Extracted verbatim, not edited. Do not import or run this file outside the harness.
#
# Source:   https://github.com/AlibabaResearch/DAMO-ConvAI
# Commit:   faf754671f5b850e1b4d1ff870db37a6a2480df6
# File:     bird/llm/src/evaluation.py, function execute_sql (lines 17 to 31)
# Licence:  MIT, Copyright (c) 2022 Alibaba Research (LICENSE-DAMO-ConvAI.txt)
# Same rule elsewhere (not extracted: the clone has no licence file): bird-bench/mini_dev,
# commit 1c49a375e76c471e218564da3f4617513d33e371, evaluation/evaluation_ex.py calculate_ex:
# ``set(predicted_res) == set(ground_truth_res)`` on the rows fetchall() returns.
import sqlite3


def execute_sql(predicted_sql,ground_truth, db_path):
    conn = sqlite3.connect(db_path)
    # Connect to the database
    cursor = conn.cursor()
    cursor.execute(predicted_sql)
    predicted_res = cursor.fetchall()
    cursor.execute(ground_truth)
    ground_truth_res = cursor.fetchall()
    res = 0
    if set(predicted_res) == set(ground_truth_res):
        res = 1
    return res

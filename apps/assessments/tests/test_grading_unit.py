from decimal import Decimal as D

import pytest

from apps.assessments import grading as g

M, N = D("2"), D("0.5")


@pytest.mark.parametrize("qtype,key,ans,expect", [
    ("single", {"correct_ids": [5]}, 5, (True, M)), ("single", {"correct_ids": [5]}, 6, (False, -N)), ("single", {"correct_ids": [5]}, None, (False, D(0))),
    ("multiple", {"correct_ids": [1, 2]}, [2, 1], (True, M)), ("multiple", {"correct_ids": [1, 2]}, [1], (False, -N)), ("multiple", {"correct_ids": [1, 2]}, [], (False, D(0))),
    ("ordering", {"order": [3, 1, 2]}, [3, 1, 2], (True, M)), ("ordering", {"order": [3, 1, 2]}, [1, 3, 2], (False, -N)),
    ("matching", {"pairs": {"1": "a", "2": "b"}}, {"2": "b", "1": "a"}, (True, M)), ("matching", {"pairs": {"1": "a", "2": "b"}}, {"1": "a"}, (False, -N)),
    ("fill_blank", {"answers": [["Paris", "paris"], "x"]}, [" PARIS ", "X"], (True, M)), ("fill_blank", {"answers": [["a"]]}, ["b"], (False, -N)),
    ("fill_blank", {"answers": [["a"]], "case_sensitive": True}, ["A"], (False, -N)),
    ("short", {"accepted": ["42"]}, " 42 ", (True, M)), ("short", {"accepted": ["42"]}, "43", (False, -N)),
    ("short", {"accepted": []}, "free text", (None, None)), ("short", {"accepted": []}, "", (False, D(0))),
    ("long", {}, "essay", (None, None)), ("long", {}, "", (False, D(0))), ("coding", {}, "print(1)", (None, None)),
])
def test_grade(qtype, key, ans, expect):
    assert g.grade(qtype, key, ans, M, N) == expect


@pytest.mark.parametrize("qtype,snap,ans,ok", [
    ("single", {"options": [{"id": 1}]}, 1, True), ("single", {"options": [{"id": 1}]}, 2, False), ("single", {"options": [{"id": 1}]}, True, False),
    ("multiple", {"options": [{"id": 1}, {"id": 2}]}, [1, 1], False), ("multiple", {"options": [{"id": 1}, {"id": 2}]}, [1, 2], True),
    ("ordering", {"options": [{"id": 1}, {"id": 2}]}, [1], False), ("matching", {"left": [{"id": 1}], "right": ["a"]}, {"1": "a"}, True),
    ("matching", {"left": [{"id": 1}], "right": ["a"]}, {"1": "zzz"}, False), ("fill_blank", {"blanks": 1}, ["x"], True), ("fill_blank", {"blanks": 1}, [], False),
    ("long", {"max_length": 3}, "abcd", False), ("long", {"max_length": 3}, "abc", True), ("short", {"max_length": 3}, 5, False),
])
def test_answer_shape(qtype, snap, ans, ok):
    if ok:
        g.validate_answer_shape(qtype, snap, ans)
    else:
        with pytest.raises(ValueError):
            g.validate_answer_shape(qtype, snap, ans)

"""Sufficient statistics of the already verified public football11 score archives.

Rebuild with football11.history.historic_rows at its pinned revisions. Include
regulation scores dated before 2026-11-30 and seasons starting within three
years of the newest available season for that league. The completed archive
verification supplies an earliest known local availability bound for the inputs.
"""

INPUTS_KNOWN_AT = "2026-11-30T06:42:28.619818Z"
VERIFICATION_SHA256 = "96f5ae0602135f06934ae5046895767107a8db0be256468c3f513b3915a34ba3"
PUBLISHED_REPLAY_SHA256 = "1f3c5f90dd4f71745f6c670e5431e1b2cc799580c81707285909c7ca4c0e6a75"

# Matches, home goals, away goals, earliest and latest regulation result dates.
HISTORICAL_GOALS = {
    'aus': (643, 1106, 922, '2021-11-19', '2025-05-04'),
    'bel1': (416, 650, 478, '2024-07-26', '2025-11-02'),
    'bra': (657, 1001, 697, '2025-03-29', '2026-09-20'),
    'den': (384, 614, 529, '2023-07-21', '2025-05-25'),
    'ere': (1223, 2138, 1672, '2022-08-05', '2026-05-17'),
    'jap': (1128, 1549, 1311, '2022-02-18', '2025-05-03'),
    'mls': (1626, 2777, 1991, '2022-02-26', '2025-05-04'),
    'nor': (524, 871, 695, '2023-04-10', '2025-05-04'),
    'por': (1224, 1806, 1443, '2022-08-05', '2026-05-16'),
    'scop': (456, 732, 572, '2023-08-05', '2025-05-18'),
}

"""Read tables out of a mysqldump file (the game's nightly backup) without a database server.

    from dumpread import load
    tables = load("travian.sql", ["s1_users", "s1_vdata"])   # {table: [ {column: text value}, ... ]}

Values stay text, as they are in the dump. Only used by make_fixture.py.
"""
import re


def _rows(s):
    """The value tuples of one INSERT statement's VALUES part."""
    rows, i, n = [], 0, len(s)
    while i < n:
        if s[i] != '(':
            i += 1
            continue
        i += 1
        row, cur, quoted = [], '', False
        while i < n:
            ch = s[i]
            if quoted:
                if ch == '\\':
                    cur += s[i + 1]
                    i += 2
                    continue
                if ch == "'":
                    quoted = False
                else:
                    cur += ch
                i += 1
                continue
            if ch == "'":
                quoted = True
            elif ch == ',':
                row.append(cur)
                cur = ''
            elif ch == ')':
                row.append(cur)
                i += 1
                break
            else:
                cur += ch
            i += 1
        rows.append(row)
    return rows


def load(path, tables):
    want = set(tables)
    cols, data = {}, {t: [] for t in want}
    creating, inserting, buf = None, None, []

    def flush():
        for r in _rows(''.join(buf)):
            data[inserting].append(dict(zip(cols[inserting], r)))

    with open(path, encoding='utf-8', errors='replace') as f:
        for line in f:
            if inserting:
                buf.append(line)
                if line.rstrip().endswith(';'):
                    flush()
                    inserting, buf = None, []
                continue
            m = re.match(r"CREATE TABLE `(\w+)`", line)
            if m:
                creating = m.group(1) if m.group(1) in want else None
                if creating:
                    cols[creating] = []
                continue
            if creating:
                if line.startswith('  `'):
                    cols[creating].append(line.split('`')[1])
                elif line.startswith(')'):
                    creating = None
                continue
            m = re.match(r"INSERT INTO `(\w+)` VALUES", line)
            if m and m.group(1) in want:
                inserting, buf = m.group(1), [line[m.end():]]
                if line.rstrip().endswith(';'):
                    flush()
                    inserting, buf = None, []
    return data

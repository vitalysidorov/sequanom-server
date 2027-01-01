import json


def load_mutscan_json(path):
    raw = path.read_text(encoding="ascii")
    try:
        return json.loads(raw), False
    except json.JSONDecodeError:

        out = []
        for line in raw.splitlines():
            if line.lstrip().startswith('"qual":"'):
                first = line.find('"qual":"') + len('"qual":"')
                end = line.rfind('"')
                assert end >= first
                line = line[:first - 1] + json.dumps(line[first:end]) + line[end + 1:]
            out.append(line)
        return json.loads("\n".join(out)), True

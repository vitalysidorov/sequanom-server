from pathlib import Path
import xml.etree.ElementTree as ET

REPORTS = Path(__file__).resolve().parents[1] / "backend/target/failsafe-reports"
SUITES = ("DbVersionServiceIT", "VariantScreenServiceIT")


def main():
    for suite in SUITES:
        matches = list(REPORTS.glob(f"TEST-*.{suite}.xml"))
        if len(matches) != 1:
            raise SystemExit(f"Missing or ambiguous report: {suite}")
        root = ET.parse(matches[0]).getroot()
        tests = int(root.attrib["tests"])
        skipped = int(root.attrib.get("skipped", 0))
        errors = int(root.attrib.get("errors", 0)) + int(root.attrib.get("failures", 0))
        if not tests or skipped or errors:
            raise SystemExit(f"{suite}: tests={tests}, skipped={skipped}, errors/failures={errors}")
        print(f"{suite}: {tests} passed")


if __name__ == "__main__":
    main()

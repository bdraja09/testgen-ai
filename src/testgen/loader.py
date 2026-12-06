from __future__ import annotations
import csv
from pathlib import Path
from .models import Requirement

REQUIRED_COLUMNS = {"requirement_id", "original_requirement", "indice_technique_non_valide", "source_dans_le_depot", "strate"}

def load_requirements(path: str | Path) -> list[Requirement]:
    with Path(path).open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        missing = REQUIRED_COLUMNS - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"Missing CSV columns: {', '.join(sorted(missing))}")
        requirements = []
        for row in reader:
            row["strate"] = row["strate"].strip()[:1].upper()
            requirements.append(Requirement.model_validate(row))
        return requirements

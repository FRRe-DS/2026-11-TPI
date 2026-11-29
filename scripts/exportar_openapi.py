"""
Exporta la especificación OpenAPI formal de M7 a `docs/openapi.yml`.

Uso:
    python scripts/exportar_openapi.py
    python scripts/exportar_openapi.py --check
"""
import argparse
import sys
from pathlib import Path

import yaml

RAIZ_PROYECTO = Path(__file__).resolve().parent.parent
BACKEND_DIR = RAIZ_PROYECTO / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.main import app  # noqa: E402

DESTINO_POR_DEFECTO = RAIZ_PROYECTO / "docs" / "openapi.yml"


class _NoAliasSafeDumper(yaml.SafeDumper):
    def ignore_aliases(self, data):
        return True


def renderizar_openapi_yaml() -> str:
    """Serializa el contrato OpenAPI generado por FastAPI en formato YAML determinístico."""
    esquema = app.openapi()
    return yaml.dump(
        esquema,
        Dumper=_NoAliasSafeDumper,
        sort_keys=False,
        allow_unicode=True,
        width=100,
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Exporta o verifica la especificación OpenAPI estática de M7."
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DESTINO_POR_DEFECTO,
        help="Ruta del archivo YAML de salida (por defecto: docs/openapi.yml).",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verifica que el archivo existente coincida con el esquema generado por la app.",
    )
    args = parser.parse_args()

    contenido_actual = renderizar_openapi_yaml()

    if args.check:
        if not args.output.exists():
            print(f"ERROR: No existe {args.output}. Ejecutá: python scripts/exportar_openapi.py")
            return 1
        contenido_archivo = args.output.read_text(encoding="utf-8")
        if contenido_archivo != contenido_actual:
            print(
                f"ERROR: {args.output} está desactualizado respecto a FastAPI. "
                "Ejecutá: python scripts/exportar_openapi.py"
            )
            return 1
        print(f"OK: {args.output} está sincronizado con la aplicación FastAPI.")
        return 0

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(contenido_actual, encoding="utf-8")
    print(f"Especificación OpenAPI exportada en: {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

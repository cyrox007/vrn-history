"""Загрузка явно описанного пакета закрытых архивных страниц."""
import argparse
import json

from database import SessionFactory
from services.archive_import import run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--dry-run", action="store_true", help="План без записи (по умолчанию)")
    modes.add_argument("--apply", action="store_true", help="Явно разрешить запись")
    parser.add_argument("--actor-id", type=int, required=True, help="ID действующего администратора")
    parser.add_argument("--manifest", required=True, help="Локальный JSON-манифест")
    args = parser.parse_args()
    try:
        with SessionFactory() as db:
            try:
                result = run(db, actor_id=args.actor_id, manifest_path=args.manifest, apply=args.apply)
                if args.apply and result["ready"]:
                    db.commit()
                else:
                    db.rollback()
            except Exception:
                db.rollback()
                raise
    except Exception as exc:
        # Не выводить SQL, байты скана, имена файлов и архивные локаторы.
        print(json.dumps({"error": type(exc).__name__}))
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["ready"] else 2


if __name__ == "__main__":
    raise SystemExit(main())

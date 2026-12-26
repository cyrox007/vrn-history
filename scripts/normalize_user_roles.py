"""Явное назначение ролей наследованным аккаунтам; без записи по умолчанию."""
import argparse
import json
from pathlib import Path

from sqlalchemy import select

from components.models.user import User, normalize_role
from database import SessionFactory
from services.admin_audit import stage_user_activity


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Повтор идентификатора в файле соответствий")
        result[key] = value
    return result


def read_mapping(path):
    if path is None:
        return {}
    data = json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
    if not isinstance(data, dict):
        raise ValueError("Ожидается JSON-объект: ID аккаунта → роль")
    result = {}
    for key, role in data.items():
        if not (key.isascii() and key.isdecimal() and key[0] != "0") or (role is not None and normalize_role(role) is None):
            raise ValueError("Требуются положительные ID без ведущих нулей и роли admin/editor/researcher либо null")
        result[int(key)] = role
    return result


def run(db, mapping=None, *, apply=False):
    """План и применение используют одну выборку/валидацию. Commit выполняет вызывающий."""
    if db.new or db.dirty or db.deleted:
        raise ValueError("Для нормализации требуется отдельная чистая ORM-сессия")
    mapping = {} if mapping is None else mapping
    if not isinstance(mapping, dict) or any(
        type(key) is not int or key < 1 or (role is not None and normalize_role(role) is None)
        for key, role in mapping.items()
    ):
        raise ValueError("Недопустимое соответствие аккаунтов и ролей")

    stmt = select(User).order_by(User.id).execution_options(populate_existing=True)
    if apply:
        User._lock_admin_lifecycle(db)
        stmt = stmt.with_for_update()
    with db.no_autoflush:
        users = list(db.scalars(stmt))
    ids = {user.id for user in users}
    if set(mapping) - ids:
        raise ValueError("В соответствии присутствуют несуществующие ID")

    changes, unresolved, malformed, conflicts, left_unassigned = [], [], [], [], []
    admins, editors, researchers = 0, 0, 0
    for user in users:
        old_role = user.role
        if user.user_data is not None and not isinstance(user.user_data, dict):
            if user.id in mapping and mapping[user.id] is None:
                left_unassigned.append(user.id)
            else:
                malformed.append(user.id)
            continue
        if old_role is None:
            if user.id not in mapping:
                unresolved.append(user.id)
            elif mapping[user.id] is None:
                left_unassigned.append(user.id)
            else:
                changes.append((user, mapping[user.id]))
        elif user.id in mapping and mapping[user.id] != old_role:
            conflicts.append(user.id)
        final_role = old_role or mapping.get(user.id)
        admins += final_role == "admin" and not user.is_blocked
        editors += final_role == "editor" and not user.is_blocked
        researchers += final_role == "researcher" and not user.is_blocked

    ready = bool(admins) and not (unresolved or malformed or conflicts)
    summary = {
        "mode": "apply" if apply else "dry-run",
        "scanned": len(users),
        "admin_after": admins,
        "editor_after": editors,
        "researcher_after": researchers,
        "unresolved": unresolved,
        "left_unassigned": left_unassigned,
        "malformed_profiles": malformed,
        "conflicting_explicit_roles": conflicts,
        "planned": [{"id": user.id, "role": role} for user, role in changes],
        "ready": ready,
        "updated": 0,
    }
    if apply and ready:
        for user, role in changes:
            user.role = role
            user.revoke_sessions()
            stage_user_activity(db, actor_id=None, username="system:normalize_user_roles",
                                target_id=user.id, action="user.role",
                                description="Нормализация роли пользователя",
                                changes={"role_before": None, "role_after": role}, revoke=True)
        if changes:
            db.flush()
        summary["updated"] = len(changes)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="План без записи (по умолчанию)")
    mode.add_argument("--apply", action="store_true", help="Применить явно подтверждённое соответствие")
    parser.add_argument("--mapping", help="JSON-файл соответствия ID аккаунтов и ролей")
    args = parser.parse_args()
    if args.apply and not args.mapping:
        parser.error("--apply требует --mapping")
    try:
        mapping = read_mapping(args.mapping)
        with SessionFactory() as db:
            try:
                result = run(db, mapping, apply=args.apply)
                if args.apply and result["ready"]:
                    db.commit()
                else:
                    db.rollback()
            except Exception:
                db.rollback()
                raise
    except Exception as exc:
        # Не выводим содержимое файла, логины, email, хеши или произвольные поля.
        print(json.dumps({"error": type(exc).__name__}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["ready"] else 2


if __name__ == "__main__":
    raise SystemExit(main())

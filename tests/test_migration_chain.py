"""Static integrity checks for the Alembic revision graph."""
import ast
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
VERSIONS = ROOT / "alembic" / "versions"


def _literal_assignment(tree, name):
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == name
        ):
            return ast.literal_eval(node.value)
        if (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == name
        ):
            return ast.literal_eval(node.value)
    raise AssertionError(f"Не найдено поле {name}")


def _parents(value):
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    return tuple(value)


class MigrationChainTests(unittest.TestCase):
    def test_revision_graph_has_one_root_one_head_and_no_cycles(self):
        graph = {}
        files = sorted(VERSIONS.glob("*.py"))
        self.assertTrue(files, "Не найдены миграции Alembic")

        for path in files:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            revision = _literal_assignment(tree, "revision")
            down_revision = _literal_assignment(tree, "down_revision")
            self.assertNotIn(revision, graph, f"Повтор revision: {revision}")
            graph[revision] = _parents(down_revision)

        missing = {
            parent
            for parents in graph.values()
            for parent in parents
            if parent not in graph
        }
        self.assertFalse(missing, f"Не найдены родительские миграции: {sorted(missing)}")

        roots = [revision for revision, parents in graph.items() if not parents]
        referenced = {parent for parents in graph.values() for parent in parents}
        heads = [revision for revision in graph if revision not in referenced]
        self.assertEqual(len(roots), 1, f"Ожидался один корень, найдено: {roots}")
        self.assertEqual(len(heads), 1, f"Ожидалась одна head-миграция, найдено: {heads}")

        visited = set()
        active = set()

        def visit(revision):
            if revision in active:
                self.fail(f"Цикл в цепочке миграций около {revision}")
            if revision in visited:
                return
            active.add(revision)
            for parent in graph[revision]:
                visit(parent)
            active.remove(revision)
            visited.add(revision)

        for revision in graph:
            visit(revision)
        self.assertEqual(visited, set(graph))


if __name__ == "__main__":
    unittest.main()

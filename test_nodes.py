"""Run with: uv run python -m unittest -v
The model is faked: each "summary" is just the list of messages it saw, so a test can
check exactly which messages survived."""
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import unittest

# Must happen before importing nodes, which opens the database on import.
_tmp = tempfile.TemporaryDirectory()
os.environ["GITGPT_DB"] = os.path.join(_tmp.name, "test.db")

import nodes


def msgs(text):
    return set(re.findall(r"msg\w+", text))


def context(node_id):
    return msgs(" ".join(m["content"] for m in nodes.path_summary_collection(node_id)))


class GraphTest(unittest.TestCase):
    def setUp(self):
        self.calls = 0
        nodes.model_summary = self.fake_model

    def fake_model(self, messages):
        self.calls += 1
        return " ".join(sorted(msgs(messages[0]["content"])))

    def chain(self, parent_id, names):
        for name in names:
            parent_id = nodes.add_node(parent_id, "user", f"msg{name}").id
        return parent_id

    def split(self):
        base = self.chain(None, ["Base"])
        return base, self.chain(base, ["A1", "A2"]), self.chain(base, ["B1", "B2"])

    # --- context ---
    def test_long_chat_never_loses_a_message(self):
        tip = None
        for i in range(40):
            tip = self.chain(tip, [i])
            self.assertEqual(context(tip), {f"msg{j}" for j in range(i + 1)})
            self.assertLessEqual(len(nodes.path_summary_collection(tip)), 12)

    def test_branch_summary_covers_whole_conversation(self):
        tip = self.chain(None, range(5))
        nodes.convert_branch(tip)
        self.assertEqual(context(self.chain(tip, ["Next"])), {f"msg{i}" for i in range(5)} | {"msgNext"})

    def test_failed_branch_can_be_retried(self):
        tip = self.chain(None, ["X"])
        def broken(_):
            raise ConnectionError
        nodes.model_summary = broken
        with self.assertRaises(ConnectionError):
            nodes.convert_branch(tip)
        nodes.model_summary = self.fake_model
        self.assertIsNotNone(nodes.convert_branch(tip).branch_id)
        with self.assertRaises(ValueError):
            nodes.convert_branch(tip)

    # --- merge ---
    def test_preview_separates_shared_and_unique_history(self):
        base, a, b = self.split()
        preview = nodes.merge_preview(a, b)
        self.assertEqual(preview.base_id, base)
        self.assertEqual(msgs(preview.background), {"msgBase"})
        self.assertEqual(msgs(preview.summary_a), {"msgA1", "msgA2"})
        self.assertEqual(msgs(preview.summary_b), {"msgB1", "msgB2"})

    def test_merge_choices(self):
        _, a, b = self.split()
        sides = {"a": {"msgA1", "msgA2"}, "b": {"msgB1", "msgB2"}}
        for choice, expected in [("a", sides["a"]), ("b", sides["b"]), ("both", sides["a"] | sides["b"])]:
            merged = nodes.merge_nodes(a, b, choice, "msgDecision")
            self.assertEqual((merged.parent_id, merged.merge_parent_id), (a, b))
            self.assertEqual(context(self.chain(merged.id, ["After"])),
                             expected | {"msgBase", "msgDecision", "msgAfter"})
        with self.assertRaises(ValueError):
            nodes.merge_nodes(a, b, "c")

    def test_merge_reuses_the_preview(self):
        _, a, b = self.split()
        preview = nodes.merge_preview(a, b)
        before = self.calls
        self.assertIn(preview.summary_a, nodes.merge_nodes(a, b, "both").content)
        self.assertEqual(self.calls, before)

    def test_checkpoint_saves_a_model_call(self):
        _, a, b = self.split()
        nodes.merge_preview(a, b)
        without = self.calls
        base, a, b = self.split()
        nodes.convert_branch(base)
        self.calls = 0
        nodes.merge_preview(a, b)
        self.assertEqual(self.calls, without - 1)

    def test_nothing_to_merge(self):
        base, a, _ = self.split()
        for pair in [(a, a), (base, a), (a, base), (a, "missing")]:
            with self.assertRaises(ValueError):
                nodes.merge_preview(*pair)

    def test_second_merge_uses_newest_base(self):
        """After a merge, the base must be found through the second parent too."""
        _, a, b = self.split()
        merged = nodes.merge_nodes(a, b, "both").id
        b_more = self.chain(b, ["B3"])
        preview = nodes.merge_preview(merged, b_more)
        self.assertEqual(preview.base_id, b)
        self.assertEqual(msgs(preview.summary_b), {"msgB3"})

    def test_separate_conversations_can_merge(self):
        preview = nodes.merge_preview(self.chain(None, ["P"]), self.chain(None, ["Q"]))
        self.assertIsNone(preview.base_id)

    def test_tips(self):
        _, a, b = self.split()
        tips = {t["node_id"] for t in nodes.list_tips()}
        self.assertTrue({a, b} <= tips)
        merged = nodes.merge_nodes(a, b, "both").id
        tips = {t["node_id"] for t in nodes.list_tips()}
        self.assertIn(merged, tips)
        self.assertFalse({a, b} & tips)

    # --- storage ---
    def test_sees_nodes_from_another_process(self):
        out = subprocess.run([sys.executable, "-c", "import nodes; print(nodes.add_node(None, 'user', 'hi').id)"],
                             capture_output=True, text=True, check=True, cwd=os.path.dirname(os.path.abspath(__file__)))
        self.assertTrue(nodes.node_exists_in_db(out.stdout.strip()))

    def test_everything_survives_a_restart(self):
        _, a, b = self.split()
        nodes.convert_branch(a)
        merged = nodes.merge_nodes(a, b, "both")
        branched = nodes.get_node(a)
        nodes.node_collection.clear()
        self.assertEqual(nodes.get_node(merged.id), merged)
        self.assertEqual(nodes.get_node(a), branched)

    def test_old_database_is_upgraded(self):
        path = os.path.join(_tmp.name, "old.db")
        con = sqlite3.connect(path)
        con.execute("CREATE TABLE nodes (id TEXT PRIMARY KEY, parent_id TEXT, role TEXT NOT NULL, content TEXT NOT NULL,"
                    " branch_id TEXT, recent_summary TEXT, rolling_summary TEXT, distance INTEGER NOT NULL DEFAULT 0)")
        con.execute("INSERT INTO nodes VALUES ('old1', NULL, 'user', 'hi', NULL, NULL, NULL, 0)")
        con.commit()
        con.close()
        original, nodes.DB_PATH = nodes.DB_PATH, path
        try:
            nodes._init_db()
            self.assertEqual(nodes.get_node("old1").content, "hi")
        finally:
            nodes.DB_PATH = original


if __name__ == "__main__":
    unittest.main()

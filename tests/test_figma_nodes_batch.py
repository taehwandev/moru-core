import sys
import unittest
from pathlib import Path
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "figma-handoff"))

from figma_flow_fetch import _chunk_node_ids as flow_batches
from figma_metadata_fetch import _chunk_node_ids as metadata_batches


class FigmaNodesBatchTests(unittest.TestCase):
    def test_both_fetchers_consume_ordered_batch_sizes(self):
        ids = ["a ~*+", "é", "é"]
        for fetcher in (flow_batches, metadata_batches):
            with patch("figma_nodes_batch.extraction_rows", return_value=[2, 1]) as probe:
                self.assertEqual(fetcher(ids), [ids[:2], ids[2:]])
                self.assertEqual(probe.call_args.args[:2], ("figma-nodes-partition", [ids, 100, 7000]))

    def test_malformed_sizes_use_exact_urlencode_fallback(self):
        ids = ["a ~*+", "é", "x"]
        with patch("figma_nodes_batch.extraction_rows", return_value=[True, 2]):
            self.assertEqual(flow_batches(ids, 100, 22), [ids[:2], ids[2:]])
            self.assertEqual(flow_batches(ids, 100, 21), [ids[:1], ids[1:]])
            self.assertEqual(flow_batches(ids, 1, 1), [[node_id] for node_id in ids])

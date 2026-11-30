import unittest
from threading import Barrier
from unittest.mock import patch

from app import sources


class LiveSearch(unittest.TestCase):
    def test_providers_overlap_and_partial_results_keep_source_order(self):
        started = Barrier(3, timeout=5)

        def arxiv(topic, *, broaden):
            self.assertTrue(broaden)
            started.wait()
            return list(range(5))

        def semantic(topic):
            started.wait()
            raise TimeoutError()

        def wikipedia(topic):
            started.wait()
            return ["wiki"]

        with (patch.object(sources, "search", arxiv),
              patch.object(sources, "semantic", semantic),
              patch.object(sources, "wikipedia", wikipedia)):
            self.assertEqual(sources.live("attention"),
                             ([0, 1, 2, 3, "wiki"], ["Semantic Scholar: TimeoutError"]))

import unittest
from core.sftp_paging import DirectoryPages, pages


class DirectoryNavigation(unittest.TestCase):
    def test_partial_final_and_back(self):
        p = DirectoryPages(); stream = pages(iter(range(43)))
        p.received(*next(stream)); self.assertEqual(p.label, 'Page 1')
        p.received(*next(stream)); self.assertEqual(p.rows, list(range(20,40)))
        self.assertTrue(p.visit(0)); self.assertEqual(p.rows, list(range(20)))
        self.assertTrue(p.visit(1)); p.received(*next(stream))
        self.assertEqual(p.label, 'Page 3 of 3'); self.assertEqual(p.rows, [40,41,42]); self.assertFalse(p.visit(3))

    def test_exact_multiple_has_no_blank_final_page(self):
        p = DirectoryPages()
        for batch,done in pages(iter(range(40))): p.received(batch,done)
        self.assertEqual(p.label,'Page 2 of 2'); self.assertEqual(len(p.rows),20)

    def test_empty_directory(self):
        p=DirectoryPages(); p.received([],True); self.assertFalse(p.visit(0)); self.assertEqual(p.rows,[])

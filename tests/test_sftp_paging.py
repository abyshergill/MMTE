import shlex
import threading
import types
import unittest
from unittest.mock import Mock, patch
from core.sftp_paging import entries, pages, Task, usage_command, human_size


def attr(name, mode=0o100644):
    return types.SimpleNamespace(filename=name, st_mode=mode)


class PagingTests(unittest.TestCase):
    def test_only_twenty_consumed(self):
        source = iter(range(56)); seq = pages(source)
        self.assertEqual(next(seq), (list(range(20)), False)); self.assertEqual(next(source), 20)

    def test_page_boundaries(self):
        for n in (0,1,19,20,21,40,43):
            batches = list(pages(iter(range(n))))
            self.assertTrue(batches[-1][1]); self.assertEqual([x for b,_ in batches for x in b], list(range(n)))

    def test_search_does_not_follow_links(self):
        sftp = Mock(); tree = {'/':[attr('sub',0o40755),attr('link',0o120777)], '/sub':[attr('f.LOG')]}
        sftp.listdir_iter.side_effect=lambda path,read_aheads: iter(tree[path]); stop=threading.Event()
        self.assertEqual([row[2] for row in entries(sftp,'/',stop,'log')], ['/sub/f.LOG']); sftp.stat.assert_not_called()

    def test_search_stop(self):
        sftp=Mock(); sftp.listdir_iter.return_value=iter([attr('a1'),attr('a2')]); stop=threading.Event()
        it=entries(sftp,'/',stop,'a'); self.assertEqual(next(it)[2],'/a1'); stop.set(); self.assertEqual(list(it),[])

    def test_cancel_paused_worker_and_channel_isolation(self):
        transport=Mock(); chan=transport.open_session.return_value; sftp=Mock(); reads=[]
        def stream(*args,**kw):
            for i in range(1000): reads.append(i); yield attr(str(i))
        sftp.listdir_iter.side_effect=stream; arrived=threading.Event(); task=Task(); got=[]
        def deliver(rows,done,note): got.append(len(rows)); arrived.set()
        with patch.dict('sys.modules',paramiko=types.SimpleNamespace(SFTPClient=lambda ch:sftp)):
            worker=threading.Thread(target=task.run,args=(transport,'/',None,False,deliver),daemon=True); worker.start()
            self.assertTrue(arrived.wait(2)); self.assertEqual(len(reads),20); arrived.clear(); task.more.set()
            self.assertTrue(arrived.wait(2)); task.cancel(); worker.join(2)
        self.assertFalse(worker.is_alive()); self.assertEqual(got,[20,20]); chan.close.assert_called(); transport.close.assert_not_called()

    def test_size_and_quoted_path(self):
        self.assertEqual(human_size(1024**3),'1.0 GiB'); path="/tmp/a ' b; dollar$"
        self.assertEqual(shlex.split(usage_command(path)), ['du','-sh','--',path])

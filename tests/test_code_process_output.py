"""Operational output is bounded; project files and Git changes stay complete."""
import io
import threading
from types import SimpleNamespace
from server.code_job_output import Output


def test_project_output_rotates_without_a_second_copy_or_project_file_loss(tmp_path):
    items={};lock=threading.RLock();output=Output(tmp_path/'jobs',65536,items,lock)
    project=tmp_path/'real-project.bin';project.write_bytes(b'project source is not a log')
    path=output.directory/'first.log';path.touch()
    items['first']=dict(process=SimpleNamespace(poll=lambda:None),pump=SimpleNamespace(is_alive=lambda:False),
        path=path,stored=0,total=0,base=0,metadata=256)
    output.reserve(256)
    for _ in range(30):output.append('first',b'x'*32768)
    output.append('first',b'last output')
    data,offset,more,skipped=output.read('first',0)
    assert skipped>0 and b'last output' in data and not more
    assert offset==30*32768+len(b'last output')
    assert sum(p.stat().st_size for p in output.directory.glob('*'))+output.metadata<=65536
    assert project.read_bytes()==b'project source is not a log'
    items['first']['process']=SimpleNamespace(poll=lambda:0)
    output.reserve(65536-256)
    assert not items and not path.exists() and output.used==0

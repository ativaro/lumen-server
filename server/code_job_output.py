"""A workload-wide byte budget for process output, on the project data volume."""
import os
from pathlib import Path
import threading


class Output:
    def __init__(self, directory, budget, items, lock):
        self.directory=Path(directory);self.directory.mkdir(mode=0o700,exist_ok=True)
        self.budget=int(budget)
        if self.budget<65536:raise ValueError('Process output budget must hold a stream chunk')
        self.items,self.lock=items,lock
        self.used=sum(path.stat().st_size for path in self.directory.glob('*.log'))
        self.metadata=0

    def room(self,size,*,current=None):
        for path in sorted(self.directory.glob('*.log'),key=lambda p:p.stat().st_mtime):
            if self.used+self.metadata+size<=self.budget:break
            if path.stem not in self.items:
                self.used-=path.stat().st_size;path.unlink();path.with_suffix('.receipt.json').unlink(missing_ok=True);path.with_suffix('.job.json').unlink(missing_ok=True)
        for identity,item in list(self.items.items()):
            if self.used+self.metadata+size<=self.budget:break
            if identity!=current and item['process'].poll() is not None and not item['pump'].is_alive():
                self.used-=item['stored'];self.metadata-=item['metadata'];item['path'].unlink(missing_ok=True);item['path'].with_suffix('.receipt.json').unlink(missing_ok=True);item['path'].with_suffix('.job.json').unlink(missing_ok=True)
                del self.items[identity]
        while self.used+self.metadata+size>self.budget and self.used:
            item=max(self.items.values(),key=lambda v:v['stored'])
            self.used-=item['stored'];item['stored']=0;item['base']=item['total']
            with item['path'].open('wb'):pass
        return self.budget-self.metadata

    def reserve(self,size):
        with self.lock:
            if self.room(size)<size:raise RuntimeError('Process output capacity is occupied by running jobs')
            self.metadata+=size

    def prune(self,cutoff):
        with self.lock:
            for identity,item in list(self.items.items()):
                if item['process'].poll() is not None and not item['pump'].is_alive() and item['path'].stat().st_mtime<cutoff:
                    self.used-=item['stored'];self.metadata-=item['metadata']
                    item['path'].unlink();item['path'].with_suffix('.receipt.json').unlink(missing_ok=True);item['path'].with_suffix('.job.json').unlink(missing_ok=True);del self.items[identity]
            for path in self.directory.glob('*.log'):
                if path.stem not in self.items and path.stat().st_mtime<cutoff:
                    self.used-=path.stat().st_size;path.unlink();path.with_suffix('.receipt.json').unlink(missing_ok=True);path.with_suffix('.job.json').unlink(missing_ok=True)

    def append(self,identity,data):
        with self.lock:
            item=self.items[identity]
            available=self.room(len(data),current=identity)
            item['total']+=len(data)
            if len(data)>available:
                data=data[-available:] if available else b''
                item['base']=item['total']-len(data)
            with item['path'].open('ab',buffering=0) as log:log.write(data)
            item['stored']+=len(data);self.used+=len(data)

    def pump(self,identity,pipe):
        try:
            while chunk:=pipe.read1(65536):self.append(identity,chunk)
        finally:pipe.close()

    def read(self,identity,offset):
        with self.lock:
            item=self.items[identity]
            start=max(offset,item['base']);skipped=max(0,start-offset)
            with item['path'].open('rb') as log:
                log.seek(start-item['base']);data=log.read(65536)
            following=start+len(data)
            return data,following,following<item['total'],skipped

import asyncio as aio
import pathlib
import struct
import os
import gameproto as gp

async def read_frame(reader):
    n,=struct.unpack("!I",await reader.readexactly(4))
    if n>65536: raise ValueError("frame too large")
    return gp.parse(await reader.readexactly(n))

class Arena:
    def __init__(self,mid,teams):
        self.teams=teams
        self.path=pathlib.Path(os.getenv("RECORDS","/tmp"))/(mid+".gn")
        self.streams={}
        self.readers=[]
        self.proc=None
        self.seq={}
        self.view={}

    async def start(self):
        self.proc=await aio.create_subprocess_exec("/tmp/net/scene_server","--port","0",
            "--width","8","--height","8","--radius","12","--team-size",str(len(self.teams[0])),
            "--record",str(self.path),stdout=aio.subprocess.PIPE)
        line=(await self.proc.stdout.readline()).split()
        if not line or line[0]!=b"LISTEN": raise RuntimeError("scene unavailable")
        for index,name in enumerate(sum(self.teams,[]),1):
            r,w=await aio.open_connection("127.0.0.1",int(line[2]))
            self.streams[name]=w
            w.write(gp.pack_join(name))
            await w.drain()
            hello=await read_frame(r)
            snapshot=await read_frame(r)
            if hello.type!=gp.WELCOME or hello.id!=index or snapshot.type!=gp.SNAPSHOT:
                raise RuntimeError("seat mismatch")
            self.seq[name]=0
            self.view[name]=next(e for e in snapshot.entities if e[0]==index)
            self.readers.append(aio.create_task(self.observe(name,index,r)))

    async def observe(self,name,seat,reader):
        while True:
            frame=await read_frame(reader)
            if frame.type!=gp.DELTA: raise RuntimeError("unexpected scene response")
            for e in frame.upd:
                if e[0]==seat: self.view[name]=e

    def play(self,name,dx,dy,skill):
        self.seq[name]+=1
        self.streams[name].write(gp.pack_input(self.seq[name],0,dx,dy,
            2 if skill==-1 else int(skill>0),max(0,skill)))
        return self.seq[name]

    async def close(self):
        if self.proc and self.proc.returncode is None:
            self.proc.terminate()
            try: await aio.wait_for(self.proc.wait(),3)
            except aio.TimeoutError:
                self.proc.kill()
                await self.proc.wait()
        for w in self.streams.values(): w.close()
        for task in self.readers: task.cancel()
        await aio.gather(*self.readers,return_exceptions=True)

    async def result(self):
        if any(t.done() for t in self.readers): raise RuntimeError("seat disconnected")
        await self.close()
        replay=await aio.create_subprocess_exec("/tmp/net/replay",str(self.path),"quadtree")
        if await replay.wait(): raise RuntimeError("record mismatch")
        # Final authoritative frame, independent of the order of client reads.
        data=self.path.read_text().rsplit("\nT ",1)[1].splitlines()
        scores={int(row[2]):int(row[-1]) for row in map(str.split,data) if row and row[0]=="S"}
        n=len(self.teams[0])
        kills=[sum(scores[i+1] for i in range(j*n,(j+1)*n)) for j in (0,1)]
        return kills


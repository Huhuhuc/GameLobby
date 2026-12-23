import ctypes as c
import os

lib=c.CDLL(os.getenv("MATCH_LIB","/tmp/matcher.so"))
class Ticket(c.Structure):
    _fields_=[("size",c.c_int),("total",c.c_int),("age_ms",c.c_int)]

lib.select_teams.argtypes=[c.POINTER(Ticket),c.c_int,c.c_int,c.POINTER(c.c_int),c.c_int]
lib.elo_delta.argtypes=[c.c_int]*3
lib.elo_delta.restype=c.c_int
lib.elo_individual.argtypes=[c.c_int]*3
lib.elo_individual.restype=c.c_int

def select(queue,size,now,fifo=False):
    n=len(queue)
    if n<2 or sum(len(t["members"]) for t in queue)<size*2:
        return None
    q=(Ticket*n)(*(Ticket(len(t["members"]),t["total"],int((now-t["since"])*1000)) for t in queue))
    sides=(c.c_int*n)()
    if lib.select_teams(q,n,size,sides,int(fifo)):
        return [[t for t,side in zip(queue,sides) if side==k] for k in (1,2)]
    return None


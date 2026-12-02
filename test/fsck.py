import struct,sys,hashlib,json
raw=open(sys.argv[1],"rb").read(); out=sys.argv[2] if len(sys.argv)>2 else None
PS=528 if len(raw)%528==0 else 512
NP=len(raw)//PS; pg=lambda n:raw[n*PS:n*PS+512]; cl=lambda c:pg(2*c)+pg(2*c+1)
PAR=[bin(i).count("1")&1 for i in range(256)]
CP=[sum(PAR[b&m]<<s for m,s in((0x55,0),(0x33,1),(0x0f,2),(0xaa,4),(0xcc,5),(0xf0,6))) for b in range(256)]
def ecc(d):
 c=0x77;a=b=0x7f
 for i,x in enumerate(d):
  c^=CP[x]
  if PAR[x]: a^=~i&0x7f; b^=i
 return bytes((c,a&0x7f,b&0x7f))
sb=pg(0); (ps,ppc,ppb,u,N,ao,ae,root,b1,b2)=struct.unpack_from("<HHHHIIIIII",sb,40)
ifc=struct.unpack_from("<32I",sb,80); bad=struct.unpack_from("<32I",sb,0xd0)
print("sb",sb[28:40],ps,ppc,ppb,hex(u),"clusters",N,"alloc",ao,ae,"root",root,"backup",b1,b2,"ifc",ifc[:3],"bad",[hex(x) for x in bad[:4]],"type",sb[336],hex(sb[337]))
if PS==528:
 er=ok=bad_=0; pat={}
 for n in range(NP):
  d=pg(n); s=raw[n*PS+512:n*PS+528]
  if s==b"\xff"*16 and d==b"\xff"*512: er+=1; continue
  if b"".join(ecc(d[i:i+128]) for i in range(0,512,128))==s[:12]: ok+=1
  else: bad_+=1; print(" ecc mismatch page",n,s.hex()) if bad_<9 else 0
  pat[s[12:].hex()]=pat.get(s[12:].hex(),0)+1
 print("pages erased",er,"ecc ok",ok,"ecc bad",bad_,"spare tail",pat)
ind=struct.unpack("<%dI"%(256*sum(1 for x in ifc if x)),b"".join(cl(x) for x in ifc if x)); print("ind",ind[:3],hex(ind[33]))
def fat(c): return struct.unpack_from("<I",cl(ind[c//256]),(c%256)*4)[0]
F=[fat(c) for c in range(ae)]; used={}; err=0; files={}
print("used",sum(1 for x in F if x>>31),"freevals",{hex(x) for x in F if not x>>31})
def chain(c,who):
 global err
 r=[]
 if c==0xffffffff: return r
 while True:
  if c>=ae or not F[c]>>31 or c in used: print("ERR chain",who,c,hex(F[c]) if c<ae else"", used.get(c)); err+=1; break
  used[c]=who; r.append(c)
  if F[c]==0xffffffff: break
  c=F[c]&0x7fffffff
 return r
def walk(c,n,path,par,idx):
 global err
 ch=chain(c,path); d=b"".join(cl(ao+x) for x in ch)
 if len(d)//512<n: print("ERR short dir",path); err+=1
 for i in range(n):
  e=d[i*512:i*512+512]; m,_,l,cr,c2,de,mo,at=struct.unpack_from("<HHI8sII8sI",e); nm=e[64:96].split(b"\0")[0].decode("ascii","replace")
  if not m&0x8000: print("   deleted slot",path,i,nm); continue
  print(f"  {path}{nm} mode={m:04x} len={l} cl={c2:x} de={de} attr={at:x} mt={mo.hex()}")
  if i==0 and path!="/" and (c2!=par or de!=idx): print("ERR dot",path,c2,de,"want",par,idx); err+=1
  if i<2: continue
  if m&0x20: walk(c2,l,path+nm+"/",c,i)
  else:
   q=chain(c2,path+nm); b=b"".join(cl(ao+x) for x in q)[:l]
   if len(b)<l: print("ERR len",path+nm,l,len(q)); err+=1
   elif len(q)>(l+1023)//1024: print("SLACK",path+nm,l,len(q))
   files[path+nm]=hashlib.sha256(b).hexdigest()
r=cl(ao+root); walk(root,struct.unpack_from("<I",r,4)[0],"/",0,0)
lost=[c for c,x in enumerate(F) if x>>31 and c not in used]; print("lost",len(lost),lost[:10],"errors",err,"files",len(files))
for b in(b1,b2): print("backup block",b,"erased" if all(pg(b*16+i)==b"\xff"*512 for i in range(16)) else pg(b*16)[:16].hex())
if out: json.dump(files,open(out,"w"))
sys.exit(1 if err or lost else 0)

"""F24 门槛用的原型（不进产品，正式模块在 PR ② 重写）：接触快解法。读 CalculiX 输入（C3D10 + 面对面接触），整体刚度只组装一次，二级预条件（二次→角点），接触按积分点无矩阵作用"""
import sys,time,re,numpy as np,numba as nb,scipy.sparse as sp,scipy.sparse.linalg as sl
from scipy.spatial import cKDTree
FACE=np.array([[0,1,2,4,5,6],[0,3,1,7,8,4],[1,3,2,8,9,5],[2,3,0,9,7,6]]); OPP=[3,2,0,1]
EDGE=np.array([[0,1],[1,2],[2,0],[0,3],[1,3],[2,3]])
def read(path):
    D={"nodes":{},"el":[],"elmat":[],"spring":[],"nset":{},"surf":{},"E":{},"bc":[],"cl":[],"pair":[],"sect":{}}; cur=None;arg={};ns=None
    el={};k_s={};spel={}
    for l in open(path,encoding="utf-8"):
        l=l.strip()
        if not l or l.startswith("**"): continue
        if l[0]=="*":
            p=[x.strip() for x in l.split(",")]; cur=p[0].upper(); arg=dict((q.split("=")+[""])[:2] for q in p[1:]); 
            if cur=="*SOLID SECTION": D["sect"][arg["ELSET"]]=arg["MATERIAL"]
            if cur=="*MATERIAL": mat=arg["NAME"]
            if cur=="*SURFACE": D["surf"][arg["NAME"]]=[]
            if cur=="*NSET": D["nset"][arg["NSET"]]=[]
            if cur=="*SPRING": sset=arg["ELSET"]; sl_=[]
            continue
        v=[x.strip() for x in l.split(",") if x.strip()]
        if cur=="*NODE": D["nodes"][int(v[0])]=[float(x) for x in v[1:4]]
        elif cur=="*ELEMENT":
            if arg["TYPE"].startswith("C3D10"): el[int(v[0])]=([int(x) for x in v[1:]],arg["ELSET"])
            elif arg["TYPE"]=="SPRING1": spel.setdefault(arg["ELSET"],[]).append(int(v[1]))
            else: raise SystemExit("单元 "+arg["TYPE"])
        elif cur=="*SPRING":
            sl_.append(v)
            if len(sl_)==2: k_s[sset]=(int(sl_[0][0]),float(sl_[1][0]))
        elif cur=="*NSET": D["nset"][arg["NSET"]]+= [int(x) for x in v]
        elif cur=="*SURFACE": D["surf"][arg["NAME"]].append((int(v[0]),int(v[1][1])-1))
        elif cur=="*ELASTIC": D["E"][mat]=(float(v[0]),float(v[1]))
        elif cur=="*CONTACT PAIR": D["pair"].append((v[0],v[1],arg["INTERACTION"]))
        elif cur=="*SURFACE BEHAVIOR": D["kn"]=float(v[0])
        elif cur=="*FRICTION": D["mu"],D["lam"]=float(v[0]),float(v[1])
        elif cur=="*BOUNDARY":
            t=D["nset"].get(v[0]) or [int(v[0])]; a=int(v[1]); b=int(v[2]) if len(v)>2 else a; x=float(v[3]) if len(v)>3 else 0.
            D["bc"].append((t,a,b,x))
        elif cur=="*CLOAD": D["cl"].append((int(v[0]) if v[0].isdigit() else v[0],int(v[1]),float(v[2])))
        elif cur in("*DLOAD","*EQUATION","*TIE","*TRANSFORM"): raise SystemExit("没做 "+cur)
    ids=np.array(sorted(D["nodes"])); used=np.zeros(ids.max()+1,int)-1
    eid=np.array(sorted(el)); T=np.array([el[e][0] for e in eid]); on=np.unique(T); used[on]=np.arange(len(on))
    D["ids"]=on; D["X"]=np.array([D["nodes"][i] for i in on]); D["T"]=used[T]; em={e:i for i,e in enumerate(eid)}
    D["Ev"]=np.array([D["E"][D["sect"][el[e][1]]] for e in eid]); D["set"]=[el[e][1] for e in eid]
    n=len(on); fix=np.zeros(3*n,bool); ub=np.zeros(3*n); f=np.zeros(3*n)
    for t,a,b,x in D["bc"]:
        for d in range(a,b+1):
            j=3*used[np.array(t)]+d-1; fix[j]=True; ub[j]=x
    for t,d,x in D["cl"]: f[3*used[np.array(D["nset"][t] if isinstance(t,str) else [t])]+d-1]+=x
    ks=np.zeros(3*n)
    for s,(d,k) in k_s.items():
        for i in spel[s]: ks[3*used[i]+d-1]+=k
    D.update(fix=fix,ub=ub,f=f,ks=ks)
    D["faces"]={k:np.array([D["T"][em[e]][FACE[s]] for e,s in v]) for k,v in D["surf"].items()}
    D["opp"]={k:np.array([D["T"][em[e]][OPP[s]] for e,s in v]) for k,v in D["surf"].items()}
    return D
g=0.5854101966249685;h_=0.1381966011250105
GP=np.array([[g,h_,h_,h_],[h_,g,h_,h_],[h_,h_,g,h_],[h_,h_,h_,g]])   # 重心坐标
def dn(L):
    d=np.zeros((10,4))
    for i in range(4): d[i,i]=4*L[i]-1
    for k,(a,b) in enumerate(EDGE): d[4+k,a]=4*L[b]; d[4+k,b]=4*L[a]
    return d
DN=np.array([dn(L) for L in GP])                       # gp×10×4
@nb.njit(cache=True,fastmath=True)
def grads(Xe,dN):
    J=np.zeros((3,3))
    for i in range(10):
        for a in range(3):
            for b in range(3): J[a,b]+=Xe[i,a]*(dN[i,b+1]-dN[i,0])
    det=J[0,0]*(J[1,1]*J[2,2]-J[1,2]*J[2,1])-J[0,1]*(J[1,0]*J[2,2]-J[1,2]*J[2,0])+J[0,2]*(J[1,0]*J[2,1]-J[1,1]*J[2,0])
    I=np.empty((3,3))
    I[0,0]=(J[1,1]*J[2,2]-J[1,2]*J[2,1])/det;I[0,1]=(J[0,2]*J[2,1]-J[0,1]*J[2,2])/det;I[0,2]=(J[0,1]*J[1,2]-J[0,2]*J[1,1])/det
    I[1,0]=(J[1,2]*J[2,0]-J[1,0]*J[2,2])/det;I[1,1]=(J[0,0]*J[2,2]-J[0,2]*J[2,0])/det;I[1,2]=(J[0,2]*J[1,0]-J[0,0]*J[1,2])/det
    I[2,0]=(J[1,0]*J[2,1]-J[1,1]*J[2,0])/det;I[2,1]=(J[0,1]*J[2,0]-J[0,0]*J[2,1])/det;I[2,2]=(J[0,0]*J[1,1]-J[0,1]*J[1,0])/det
    G=np.zeros((10,3))
    for i in range(10):
        for a in range(3):
            for b in range(3): G[i,a]+=(dN[i,b+1]-dN[i,0])*I[b,a]
    return G,det
@nb.njit(cache=True)
def pattern(T,n):
    cnt=np.zeros(n+1,np.int64)
    for e in range(len(T)):
        for i in range(10): cnt[T[e,i]+1]+=1
    for i in range(n): cnt[i+1]+=cnt[i]
    inc=np.empty(cnt[-1],np.int64);p=cnt[:-1].copy()
    for e in range(len(T)):
        for i in range(10): inc[p[T[e,i]]]=e;p[T[e,i]]+=1
    mark=np.full(n,-1,np.int64);ptr=np.zeros(n+1,np.int64)
    for i in range(n):
        c=0
        for q in range(cnt[i],cnt[i+1]):
            for j in T[inc[q]]:
                if mark[j]!=i: mark[j]=i;c+=1
        ptr[i+1]=ptr[i]+c
    col=np.empty(ptr[-1],np.int32);mark[:]=-1
    for i in range(n):
        c=ptr[i]
        for q in range(cnt[i],cnt[i+1]):
            for j in T[inc[q]]:
                if mark[j]!=i: mark[j]=i;col[c]=j;c+=1
        col[ptr[i]:c]=np.sort(col[ptr[i]:c])
    return ptr,col
@nb.njit(cache=True,fastmath=True)
def assemble(T,X,Ev,DN,ptr,col,val,C,Tc,Pe):
    ne=len(T);ke=np.zeros((10,10,3,3))
    for e in range(ne):
        E,nu=Ev[e];la=E*nu/((1+nu)*(1-2*nu));mu=E/(2*(1+nu));ke[:]=0
        for q in range(4):
            G,det=grads(X[T[e]],DN[q]);w=det/24
            for i in range(10):
                for j in range(10):
                    d=(G[i,0]*G[j,0]+G[i,1]*G[j,1]+G[i,2]*G[j,2])*mu*w
                    for a in range(3):
                        for b in range(3): ke[i,j,a,b]+=w*(la*G[i,a]*G[j,b]+mu*G[i,b]*G[j,a])
                        ke[i,j,a,a]+=d
        for i in range(10):
            I=T[e,i]
            for j in range(10):
                s=ptr[I]+np.searchsorted(col[ptr[I]:ptr[I+1]],T[e,j])
                val[s]+=ke[i,j]
        for a in range(4):
            for b in range(4):
                for i in range(10):
                    if Pe[i,a]==0: continue
                    for j in range(10):
                        if Pe[j,b]!=0:
                            for x in range(3):
                                for y in range(3): C[e,a,b,x,y]+=Pe[i,a]*Pe[j,b]*ke[i,j,x,y]
@nb.njit(parallel=True,cache=True,fastmath=True)
def spmv(ptr,col,val,x,y):
    for i in nb.prange(len(ptr)-1):
        a=b=c=0.
        for s in range(ptr[i],ptr[i+1]):
            j=3*col[s];v=val[s]
            a+=v[0,0]*x[j]+v[0,1]*x[j+1]+v[0,2]*x[j+2]
            b+=v[1,0]*x[j]+v[1,1]*x[j+1]+v[1,2]*x[j+2]
            c+=v[2,0]*x[j]+v[2,1]*x[j+1]+v[2,2]*x[j+2]
        y[3*i]=a;y[3*i+1]=b;y[3*i+2]=c
def tri6(L):
    a,b,c=L.T
    return np.stack([a*(2*a-1),b*(2*b-1),c*(2*c-1),4*a*b,4*b*c,4*c*a],1)
def dtri6(L):          # 对 (b,c)，a=1-b-c
    a,b,c=L.T;z=0*a
    return np.stack([np.stack([1-4*a,4*b-1,z,4*(a-b),4*c,-4*c],1),np.stack([1-4*a,z,4*c-1,-4*b,4*b,4*(a-c)],1)],2)
_a1,_b1,_w1=.059715871789770,.470142064105115,.132394152788506;_a2,_b2,_w2=.797426985353087,.101286507323456,.125939180544827
G7=np.array([[1/3]*3]+[[_a1 if i==k else _b1 for i in range(3)] for k in range(3)]+[[_a2 if i==k else _b2 for i in range(3)] for k in range(3)]);W7=np.array([.225]+[_w1]*3+[_w2]*3)
def refine(k):
    """每个三角形再分 k² 个小三角形，各 7 点"""
    Q=[];W=[]
    for i in range(k):
        for j in range(k-i):
            a=np.array([[i,j],[i+1,j],[i,j+1]])/k;t=[a]
            if i+j<k-1: t.append(np.array([[i+1,j+1],[i,j+1],[i+1,j]])/k)
            for v in t: v=np.column_stack([1-v.sum(1),v]);Q.append(G7@v);W.append(W7/k**2)
    return np.concatenate(Q),np.concatenate(W)
import os
G7,W7=refine(int(os.environ.get("SUB","2")))
def contact_points(X,Fs,os_,Fm,limit):
    """从面每个三角形 7 点；沿从面法向投到主面"""
    Ls=np.tile(G7,(len(Fs),1));fi=np.repeat(np.arange(len(Fs)),len(W7));w=np.tile(W7,len(Fs))
    N=tri6(Ls);dNs=dtri6(Ls);Xs=X[Fs[fi]]
    x=np.einsum("gi,gia->ga",N,Xs);t=np.einsum("gia,gik->gak",Xs,dNs);nv=np.cross(t[:,:,0],t[:,:,1]);J=np.linalg.norm(nv,axis=1);nv/=J[:,None]
    sgn=np.sign(np.einsum("ga,ga->g",nv,x-X[os_[fi]]));nv*=sgn[:,None]
    c=X[Fm[:,:3]].mean(1);tr=cKDTree(c);K=min(24,len(Fm));_,cand=tr.query(x,k=K)
    best=np.full(len(x),np.inf);mf=np.zeros(len(x),int);Lm=np.zeros((len(x),3))
    for k in range(K):
        f=cand[:,k] if K>1 else cand;Xm=X[Fm[f]];b=np.full((len(x),2),1/3)
        s=np.zeros(len(x))
        for _ in range(5):
            L=np.column_stack([1-b.sum(1),b]);r=np.einsum("gi,gia->ga",tri6(L),Xm)-x-s[:,None]*nv
            A=np.concatenate([np.einsum("gia,gik->gak",Xm,dtri6(L)),-nv[:,:,None]],2)
            ok=np.abs(np.linalg.det(A))>1e-14;d=np.zeros((len(x),3));d[ok]=np.linalg.solve(A[ok],-r[ok][:,:,None])[:,:,0]
            b+=d[:,:2];s+=d[:,2];b=np.clip(b,-3,4)
        L=np.column_stack([1-b.sum(1),b]);inside=(L.min(1)>-1e-3)&(np.abs(s)<limit)
        take=inside&(np.abs(s)<np.abs(best));best[take]=s[take];mf[take]=f[take];Lm[take]=L[take]
    ok=np.isfinite(best)
    nodes=np.concatenate([Fs[fi],Fm[mf]],1);NN=np.concatenate([N,-tri6(Lm)],1);LL=np.concatenate([Ls,-Lm],1);cn=np.concatenate([Fs[fi][:,:3],Fm[mf][:,:3]],1)
    return dict(nodes=nodes[ok],N=NN[ok],L=LL[ok],cn=cn[ok],n=nv[ok],w=(w*J/2)[ok],g0=best[ok],lost=int((~ok).sum()))
def law(ur,c,kn,mu,lam,sp_):
    """压力、切应力与切线刚度（3×3）"""
    pen=np.einsum("ga,ga->g",ur,c["n"])-c["g0"];on=pen>0;p=np.where(on,kn*pen,0)
    ut=ur-np.einsum("ga,ga->g",ur,c["n"])[:,None]*c["n"]-sp_;tt=lam*ut;m=np.linalg.norm(tt,axis=1)
    nn=np.einsum("ga,gb->gab",c["n"],c["n"]);I=np.eye(3)-nn
    D=kn*nn*on[:,None,None];slide=np.zeros(len(p),bool);tau=np.zeros_like(ur)
    if mu>0:
        slide=on&(m>mu*p);st=on&~slide;tau[st]=tt[st];D[st]+=lam*I[st]
        if slide.any():
            t=tt[slide]/m[slide][:,None];tau[slide]=mu*p[slide][:,None]*t
            D[slide]+=mu*kn*np.einsum("ga,gb->gab",t,c["n"][slide])+(mu*p[slide]*lam/m[slide])[:,None,None]*(I[slide]-np.einsum("ga,gb->gab",t,t))
    return p,tau,D,on,slide,pen
def order(X,A):
    """几何嵌套剖分：给粗网格节点排消元次序"""
    out=np.empty(len(X),int);A=A.tocsr();side=np.zeros(len(X),np.int8);stack=[(np.arange(len(X)),len(X))]
    while stack:
        s,end=stack.pop()
        if len(s)<=60: out[end-len(s):end]=s;continue
        d=np.ptp(X[s],axis=0).argmax();q=np.argsort(X[s,d],kind="stable");a,b=s[q[:len(s)//2]],s[q[len(s)//2:]]
        side[b]=1;cut=np.asarray(A[a]@side).ravel()>0;side[b]=0;c=a[cut];a=a[~cut]
        if len(a)==0: out[end-len(s):end]=s;continue
        out[end-len(c):end]=c;stack+=[(b,end-len(c)),(a,end-len(c)-len(b))]
    return out
def aggregates(A,free):
    """节点贪心聚合"""
    n=A.shape[0];return _agg(A.indptr,A.indices,n,free)
@nb.njit(cache=True)
def _agg(ptr,col,n,free):
    ag=np.full(n,-1,np.int64);k=0
    for i in range(n):
        if ag[i]>=0 or not free[i]: continue
        ok=True
        for j in col[ptr[i]:ptr[i+1]]:
            if ag[j]>=0: ok=False;break
        if ok:
            for j in col[ptr[i]:ptr[i+1]]:
                if free[j]: ag[j]=k
            ag[i]=k;k+=1
    b=ag.copy()
    for i in range(n):
        if ag[i]<0 and free[i]:
            for j in col[ptr[i]:ptr[i+1]]:
                if ag[j]>=0: b[i]=ag[j];break
    for i in range(n):
        if b[i]<0 and free[i]: b[i]=k;k+=1
    return b,k
class Coarse:
    """角点网格上的光滑聚合两层：块雅可比—切比雪夫光滑 + 刚体模态粗层直接解"""
    def __init__(s,X,graph,free):
        s.X=X;s.nf=free.reshape(-1,3);s.ag,s.k=aggregates(graph,s.nf.any(1))
        n=len(X);on=s.ag>=0;cnt=np.maximum(np.bincount(s.ag[on],minlength=s.k),1);c=np.stack([np.bincount(s.ag[on],X[on,a],s.k)/cnt for a in range(3)],1)
        r=np.zeros((n,3));r[on]=X[on]-c[s.ag[on]];r/=np.ptp(X,axis=0).max()/len(X)**(1/3)
        B=np.zeros((n,3,6));B[:,0,0]=B[:,1,1]=B[:,2,2]=1;B[:,0,4]=r[:,2];B[:,0,5]=-r[:,1];B[:,1,3]=-r[:,2];B[:,1,5]=r[:,0];B[:,2,3]=r[:,1];B[:,2,4]=-r[:,0]
        B*=s.nf[:,:,None];G=np.zeros((s.k,6,6));np.add.at(G,s.ag[on],np.einsum("iab,iac->ibc",B[on],B[on]));w,V=np.linalg.eigh(G)
        Q=V*np.where(w>1e-8*w[:,-1:],1/np.sqrt(np.maximum(w,1e-300)),0)[:,None,:];B[on]=np.einsum("iab,ibc->iac",B[on],Q[s.ag[on]])
        i=np.nonzero(on)[0];rr=np.broadcast_to((3*i[:,None]+np.arange(3))[:,:,None],(len(i),3,6));cc=np.broadcast_to((6*s.ag[i][:,None]+np.arange(6))[:,None,:],(len(i),3,6))
        s.T=sp.coo_matrix((B[i].ravel(),(rr.ravel(),cc.ravel())),(3*n,6*s.k)).tocsr();s.T.eliminate_zeros()
    def setup(s,A):
        s.A=A;n=A.shape[0]//3;bs=A.tobsr((3,3));d=np.zeros((n,3,3));row=np.repeat(np.arange(n),np.diff(bs.indptr));m=row==bs.indices;d[row[m]]=bs.data[m];s.iD=np.linalg.inv(d)
        ID=sp.bsr_matrix((s.iD,np.arange(n),np.arange(n+1)),A.shape).tocsr();x=np.random.default_rng(1).random(3*n)
        for _ in range(15): x/=np.linalg.norm(x);x=ID@(A@x)
        s.lm=1.1*np.linalg.norm(x);s.P=(s.T-(4/3/s.lm)*(ID@(A@s.T))).tocsr();s.R=s.P.T.tocsr();C=(s.R@(A@s.P)).tocsc();z=C.diagonal()<=1e-12*C.diagonal().max();C=C+sp.diags(np.where(z,1.,0.));s.f=sl.splu(C,permc_spec="MMD_AT_PLUS_A",diag_pivot_thresh=0,options=dict(SymmetricMode=True));s.nnz=s.f.nnz
    def J(s,r): return np.einsum("iab,ib->ia",s.iD,r.reshape(-1,3)).ravel()
    def sm(s,b,x,k=3):
        up,lo=s.lm,s.lm/10;th,de=(up+lo)/2,(up-lo)/2;sg=th/de;rh=1/sg;r=b if x is None else b-s.A@x;d=s.J(r)/th;x=d.copy() if x is None else x+d
        for _ in range(k-1): r=b-s.A@x;r2=1/(2*sg-rh);d=r2*rh*d+2*r2/de*s.J(r);rh=r2;x=x+d
        return x
    def cyc(s,b): x=s.sm(b,None);x=x+s.P@s.f.solve(s.R@(b-s.A@x));return s.sm(b,x)
    def solve(s,b): x=s.cyc(b);return x+s.cyc(b-s.A@x)
class Fast:
    def __init__(s,D,log=print):
        s.D=D;s.log=log;t0=time.time();X,T=D["X"],D["T"];s.n=n=len(X);s.free=(~D["fix"]).astype(float)
        s.ptr,s.col=pattern(T,n);s.val=np.zeros((s.ptr[-1],3,3));Pe=np.zeros((10,4));Pe[:4]=np.eye(4)
        for k,(a,b) in enumerate(EDGE): Pe[4+k,[a,b]]=.5
        C=np.zeros((len(T),4,4,3,3));assemble(T,X,D["Ev"],DN,s.ptr,s.col,s.val,C,None,Pe)
        dg=np.array([s.ptr[i]+np.searchsorted(s.col[s.ptr[i]:s.ptr[i+1]],i) for i in range(n)]);s.val[dg]+=np.einsum("ia,ab->iab",D["ks"].reshape(-1,3),np.eye(3));s.dg=s.val[dg].copy()
        s.cor=np.unique(T[:,:4]);m=np.full(n,-1);m[s.cor]=np.arange(len(s.cor));s.cm=m;nc=len(s.cor);tc=m[T[:,:4]]
        r=(3*tc[:,:,None,None,None]+np.arange(3)[None,None,None,:,None]);r=np.broadcast_to(r,C.shape);q=np.broadcast_to(3*tc[:,None,:,None,None]+np.arange(3)[None,None,None,None,:],C.shape)
        s.Ac=sp.coo_matrix((C.ravel(),(r.ravel(),q.ravel())),(3*nc,3*nc)).tocsr()+sp.diags(D["ks"].reshape(-1,3)[s.cor].ravel());del C
        gr=sp.coo_matrix((np.ones(16*len(T)),(np.repeat(tc,4,1).ravel(),np.tile(tc,(1,4)).ravel())),(nc,nc));s.gr=gr.tocsr()
        e=np.unique(np.sort(np.concatenate([T[:,[a,b,4+k]] for k,(a,b) in enumerate(EDGE)])[:,[0,1]],1),axis=0) if 0 else None
        md=np.zeros((n,2),int)-1
        for k,(a,b) in enumerate(EDGE): md[T[:,4+k],0]=m[T[:,a]];md[T[:,4+k],1]=m[T[:,b]]
        md[s.cor]=m[s.cor][:,None];P=sp.coo_matrix((np.full(2*n,.5),(np.repeat(np.arange(n),2),md.ravel())),(n,nc)).tocsr();s.P=sp.kron(P,sp.eye(3)).tocsr();s.PT=s.P.T.tocsr();s.cfree=s.free.reshape(-1,3)[s.cor].ravel();s.co=Coarse(X[s.cor],s.gr,s.cfree)
        h=np.sqrt(np.median([np.linalg.norm(X[f[:,0]]-X[f[:,1]],axis=1).mean()**2 for f in D["faces"].values()]))
        cs=[contact_points(X,D["faces"][a],D["opp"][a],D["faces"][b],h) for a,b,_ in D["pair"]];s.c={k:(np.concatenate([c[k] for c in cs]) if k!="lost" else sum(c[k] for c in cs)) for k in cs[0]}
        s.kn,s.mu,s.lam=D["kn"],D.get("mu",0.),D.get("lam",0.);s.tf=time.time()-t0
        log(f"节点 {n} 单元 {len(T)} 接触点 {len(s.c['w'])}（没对上 {s.c['lost']}）准备 {s.tf:.1f}s，初始间隙 {s.c['g0'].min():.3g}～{s.c['g0'].max():.3g}")
        s.fac=None;s.nmv=0
    def rel(s,u): return np.einsum("gi,gia->ga",s.c["N"],u.reshape(-1,3)[s.c["nodes"]])
    def spread(s,q):
        v=(s.c["N"][:,:,None]*(q*s.c["w"][:,None])[:,None,:]);i=s.c["nodes"].ravel();y=np.empty((s.n,3))
        for a in range(3): y[:,a]=np.bincount(i,v[:,:,a].ravel(),s.n)
        return y.ravel()
    def K(s,x):
        y=np.empty_like(x);spmv(s.ptr,s.col,s.val,x,y);return y
    def A(s,x):
        s.nmv+=1;x=x*s.free;return s.free*(s.K(x)+s.spread(np.einsum("gab,gb->ga",s.Dt,s.rel(x))))+0
    def setup(s,D):
        s.Dt=D;c=s.c;S=(D+D.transpose(0,2,1))/2
        b=s.dg.copy();v=np.einsum("gi,gab->giab",c["N"]**2*c["w"][:,None],S).reshape(-1,3,3);np.add.at(b,c["nodes"].ravel(),v)
        F=s.free.reshape(-1,3);b=b*F[:,:,None]*F[:,None,:]+np.einsum("ia,ab->iab",1-F,np.eye(3));s.iD=np.linalg.inv(b)
        t=time.time();v=np.einsum("gi,gj,gab->giajb",c["L"]*c["w"][:,None],c["L"],S)
        i=3*s.cm[c["cn"]][:,:,None]+np.arange(3);G=len(i);r=np.broadcast_to(i[:,:,:,None,None],v.shape);q=np.broadcast_to(i[:,None,None,:,:],v.shape)
        M=s.Ac+sp.coo_matrix((v.ravel(),(r.ravel(),q.ravel())),s.Ac.shape).tocsr();f=sp.diags(s.cfree);M=f@M@f+sp.diags(1-s.cfree)
        s.co.setup(M.tocsr());s.fac=s.co.f;s.tfac=time.time()-t;s.nnz=s.fac.L.nnz if 0 else s.fac.nnz
        x=np.random.default_rng(0).random(3*s.n)
        for _ in range(12): x/=np.linalg.norm(x);x=s.jac(s.A(x))
        s.lmax=1.1*np.linalg.norm(x)
    def jac(s,r): return np.einsum("iab,ib->ia",s.iD,r.reshape(-1,3)).ravel()
    def smooth(s,b,x,k=3):
        up,lo=s.lmax,s.lmax/8;th,de=(up+lo)/2,(up-lo)/2;sg=th/de;rh=1/sg;r=b-s.A(x) if x is not None else b;d=s.jac(r)/th;x=d.copy() if x is None else x+d
        for _ in range(k-1):
            r=b-s.A(x);r2=1/(2*sg-rh);d=r2*rh*d+2*r2/de*s.jac(r);rh=r2;x=x+d
        return x
    def M(s,r):
        x=s.smooth(r,None);d=r-s.A(x);c=s.cfree*(s.PT@d);z=s.co.solve(c);x=x+s.free*(s.P@z);return s.smooth(r,x)
    def krylov(s,b,tol,most=80):
        """灵活 GMRES（摩擦使矩阵不对称）"""
        be=np.linalg.norm(b);V=[b/be];Z=[];H=np.zeros((most+1,most));e=np.zeros(most+1);e[0]=be
        for j in range(most):
            z=s.M(V[j]);w=s.A(z);Z.append(z)
            for _ in range(2):
                for i in range(j+1): h=V[i]@w;H[i,j]+=h;w-=h*V[i]
            H[j+1,j]=np.linalg.norm(w);y,*_=np.linalg.lstsq(H[:j+2,:j+1],e[:j+2],rcond=None);res=np.linalg.norm(e[:j+2]-H[:j+2,:j+1]@y)
            if res<tol*be: break
            V.append(w/H[j+1,j])
        return sum(a*z for a,z in zip(y,Z)),j+1,res/be
    def step(s,u,f,ub,slip,most=40,tol=1e-6):
        D=s.D;u=np.where(D["fix"],ub,u);p=None;prev=None
        for it in range(most):
            pr,tau,Dt,on,slide,pen=law(s.rel(u),s.c,s.kn,s.mu,s.lam,slip)
            if it==0 and not on.any(): on0=s.c["g0"]<=1e-9;Dt=s.kn*np.einsum("ga,gb,g->gab",s.c["n"],s.c["n"],on0.astype(float))
            fi=s.K(u)+s.spread(pr[:,None]*s.c["n"]+tau);r=f-fi;R=np.linalg.norm(r*s.free);ref=max(np.linalg.norm(f),np.linalg.norm(fi*(1-s.free)),1e-7*s.dg[:,0,0].max()*max(np.linalg.norm(u),1e-12))
            st=(on.astype(int)+slide);ch=-1 if prev is None else int((st!=prev).sum());prev=st
            s.log(f"  {it}: 残差 {R/ref:.2e} 贴合 {on.mean():.3f} 滑 {slide.mean():.3f} 变 {ch} t={time.time()-s.t0:.0f}")
            if R/ref<tol: break
            s.setup(Dt);nm=s.nmv;t=time.time();du,k,rr=s.krylov(r*s.free,max(1e-8,min(1e-3,.1*R/ref)) if it else 1e-4)
            s.log(f"     分解 {s.tfac:.1f}s nnz {s.nnz/1e6:.1f}M  GMRES {k} 次 {time.time()-t:.1f}s")
            a=1.
            for _ in range(5):
                q=law(s.rel(u+a*du),s.c,s.kn,s.mu,s.lam,slip);R2=np.linalg.norm((f-s.K(u+a*du)-s.spread(q[0][:,None]*s.c["n"]+q[1]))*s.free)
                if R2<R or it==0: break
                a/=2
            u=u+a*du
        s.it=it;s.pr,s.tau,s.on,s.slide,s.pen=pr,tau,on,slide,pen;s.reac=fi-f
        return u
    def run(s):
        s.t0=time.time();u=s.step(np.zeros(3*s.n),s.D["f"],s.D["ub"],np.zeros((len(s.c["w"]),3)));s.u=u;s.sec=time.time()-s.t0+s.tf
        F=(s.pr[:,None]*s.c["n"]+s.tau)*s.c["w"][:,None]
        s.log(f"总 {s.sec:.1f}s 迭代 {s.it} 矩阵乘 {s.nmv}；接触合力（法向积分）{(s.pr*s.c['w']).sum():.2f} 合力向量 {F.sum(0).round(3)} 最大穿透 {s.pen.max():.3g}")
        return u
    def mises(s):
        D=s.D;U=s.u.reshape(-1,3);B=np.linalg.inv(GP);S=np.zeros((s.n,6));c=np.zeros(s.n);T=D["T"]
        g=stress(T,D["X"],U,D["Ev"],DN);co=np.einsum("ij,ejk->eik",B,g);al=np.concatenate([co]+[(co[:,[a]]+co[:,[b]])/2 for a,b in EDGE],1)
        for k in range(6): S[:,k]=np.bincount(T.ravel(),al[:,:,k].ravel(),s.n)
        S/=np.bincount(T.ravel(),minlength=s.n)[:,None];x,y,z,a,b,c=S.T
        return S,np.sqrt(.5*((x-y)**2+(y-z)**2+(z-x)**2)+3*(a*a+b*b+c*c))
@nb.njit(cache=True)
def stress(T,X,U,Ev,DN):
    o=np.zeros((len(T),4,6))
    for e in range(len(T)):
        E,nu=Ev[e];la=E*nu/((1+nu)*(1-2*nu));mu=E/(2*(1+nu))
        for q in range(4):
            G,_=grads(X[T[e]],DN[q]);H=np.zeros((3,3))
            for i in range(10):
                for a in range(3):
                    for b in range(3): H[a,b]+=U[T[e,i],a]*G[i,b]
            t=la*(H[0,0]+H[1,1]+H[2,2]);o[e,q,0]=t+2*mu*H[0,0];o[e,q,1]=t+2*mu*H[1,1];o[e,q,2]=t+2*mu*H[2,2]
            o[e,q,3]=mu*(H[0,1]+H[1,0]);o[e,q,4]=mu*(H[0,2]+H[2,0]);o[e,q,5]=mu*(H[1,2]+H[2,1])
    return o
def frd(path):
    P={};mode=None;out={}
    for l in open(path,errors="replace"):
        if l.startswith("    2C"): mode="n";continue
        if l.startswith(" -4"): mode=l[5:13].strip();out[mode]={};continue
        if l.startswith(" -3"): mode=None;continue
        if l.startswith(" -1") and mode:
            i=int(l[3:13]);v=[float(l[13+12*k:25+12*k]) for k in range((len(l.rstrip())-13)//12)];(P if mode=="n" else out[mode])[i]=v
    return P,out

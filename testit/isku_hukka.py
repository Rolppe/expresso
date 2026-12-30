# Kaskettyja iskuja, joista paine ei nouse: 300 ms ikkunat, vapaa lasku 0-iskun valeista
import re,sys,statistics as s
for f in sys.argv[1:]:
    r=[]
    for l in open(f,errors='replace'):
        m=re.match(r'EU (\d+) ([\d.]+) \S+ (\d) ([\d.]+) 4 .* rm=(\d+)',l)
        if m: r.append((int(m[1]),float(m[2]),int(m[3]),float(m[4]),int(m[5])))
    n=lambda i,j: sum(round((r[k+1][0]-r[k][0])/20)-(r[k+1][4]-r[k][4]) for k in range(i,j))+r[i][2]-r[j][2]
    ev=[];alla=[]
    for i in range(len(r)-3):
        d=r[i+3][1]-r[i][1]; k=n(i,i+3); alla.append((k,d))
        if k>=2 and d<=-1.0: ev.append((r[i][0],k,d,r[i][3],r[i+3][3]))
    by={}
    for k,d in alla: by.setdefault(k,[]).append(d)
    print(f.split('20261230-')[-1],'n=%d'%len(alla),' '.join('%d:%+.2f(%d)'%(k,s.mean(v),len(v)) for k,v in sorted(by.items())))
    for e in ev: print('   t=%d iskut=%d dp=%+.2f u %.2f->%.2f'%e)

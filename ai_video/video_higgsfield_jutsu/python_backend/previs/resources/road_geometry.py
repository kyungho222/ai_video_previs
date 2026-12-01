"""Joined environment corridors; independent of object identity or timing."""
import math as _road_math


def road_ribbon(path,left,right):
    vertices=[];faces=[]
    for i,p in enumerate(path):
        a=path[max(0,i-1)];b=path[min(len(path)-1,i+1)]
        dx,dy=b[0]-a[0],b[1]-a[1];length=max(_road_math.hypot(dx,dy),1e-9)
        nx,ny=-dy/length,dx/length
        for offset in (left,right):vertices.append([p[0]+nx*offset,p[1]+ny*offset,p[2]])
    for i in range(len(path)-1):faces.append((2*i,2*i+2,2*i+3,2*i+1))
    return vertices,faces


def _scene_road_mesh(subject,root):
    import bpy
    import math
    paths=subject.get('roadPaths') or [subject['roadPath']];width=subject['roadWidth'];yaw=math.radians(-subject['yaw'])
    def local(p):
        x,y,z=[p[i]-subject['position'][i] for i in range(3)]
        return ((math.cos(yaw)*x-math.sin(yaw)*y)/subject['size'][0],(math.sin(yaw)*x+math.cos(yaw)*y)/subject['size'][1],z/subject['size'][2])
    bands={'surface':([],[],subject['color']),'markings':([],[],(.85,.85,.75))}
    def append(kind,path,left,right,lift):
        vertices,faces=road_ribbon(path,left,right);target,polygons,_=bands[kind];base=len(target)
        target.extend(local([p[0],p[1],p[2]+lift]) for p in vertices);polygons.extend(tuple(base+i for i in f) for f in faces)
    for path in paths:
        append('surface',path,-width/2,width/2,0);mark=max(.008,min(.12,width*.015))
        for offset in (-width*.46,width*.46):append('markings',path,offset-mark/2,offset+mark/2,.003)
        distance=0
        for a,b in zip(path,path[1:]):
            length=math.dist(a,b)
            if int(distance/max(width*.3,.05))%2==0:append('markings',[a,b],-mark/2,mark/2,.004)
            distance+=length
    parts={}
    for name,(verts,faces,color) in bands.items():
        mesh=bpy.data.meshes.new(subject['id']+'_'+name);mesh.from_pydata(verts,[],faces);mesh.update()
        obj=bpy.data.objects.new(subject['id']+'_'+name,mesh);bpy.context.collection.objects.link(obj);obj.parent=root
        material=bpy.data.materials.new(subject['id']+'_'+name+'_material');material.diffuse_color=(*color,1);obj.data.materials.append(material);parts[name]=obj
    return parts

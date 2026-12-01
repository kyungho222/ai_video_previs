"""Deterministic road motion, shared by server planning and Blender execution."""
import math as _vehicle_math


def vehicle_path_sample(keys, time):
    """Monotone cubic coordinates: shared knot velocities, no axis overshoot."""
    index=next((i for i in range(len(keys)-1) if time<keys[i+1]['time']),len(keys)-2)
    a,b=keys[index:index+2]; dt=b['time']-a['time']
    u=max(0.,min(1.,(time-a['time'])/dt))
    def slope(i,axis):
        if i==0:return (keys[1]['position'][axis]-keys[0]['position'][axis])/(keys[1]['time']-keys[0]['time'])
        if i==len(keys)-1:return (keys[-1]['position'][axis]-keys[-2]['position'][axis])/(keys[-1]['time']-keys[-2]['time'])
        left=(keys[i]['position'][axis]-keys[i-1]['position'][axis])/(keys[i]['time']-keys[i-1]['time'])
        right=(keys[i+1]['position'][axis]-keys[i]['position'][axis])/(keys[i+1]['time']-keys[i]['time'])
        return 0. if left*right<=0 else 2*left*right/(left+right)
    position=[]; velocity=[]
    for axis in range(3):
        x,y=a['position'][axis],b['position'][axis]
        m,n=slope(index,axis)*dt,slope(index+1,axis)*dt
        position.append((2*u**3-3*u*u+1)*x+(u**3-2*u*u+u)*m+(-2*u**3+3*u*u)*y+(u**3-u*u)*n)
        velocity.append(((6*u*u-6*u)*x+(3*u*u-4*u+1)*m+(-6*u*u+6*u)*y+(3*u*u-2*u)*n)/dt)
    if _vehicle_math.hypot(*velocity[:2])<1e-8:
        # Stops retain the preceding path direction; stationary actors use their authored yaw.
        velocity=[b['position'][i]-a['position'][i] for i in range(3)]
    yaw=_vehicle_math.degrees(_vehicle_math.atan2(-velocity[0],velocity[1])) if any(velocity[:2]) else None
    return {'position':position,'velocity':velocity,'yaw':yaw}


def tracking_camera_step(previous_position,previous_target,desired_position,desired_target,velocity,dt,max_speed,step):
    """Transport the camera with its evaluated target, smooth only relative framing."""
    delta=[b-a for a,b in zip(previous_target,desired_target)]
    transported=[p+d for p,d in zip(previous_position,delta)]
    position,new_velocity=step(transported,desired_position,velocity,dt,max_speed,max_speed*4)
    return position,list(desired_target),new_velocity

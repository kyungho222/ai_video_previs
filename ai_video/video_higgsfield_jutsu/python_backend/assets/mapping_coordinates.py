"""Explicit provider coordinate conversion; no guessed units or axis order."""
from copy import deepcopy
import json

def normalize_model_mapping(value, *, error_type=ValueError, adjustments=None):
    """Convert the explicit model yxyx/1000 contract, never guess unknown units."""
    value = deepcopy(value)
    if isinstance(value, dict) and 'cameraSummary' not in value and 'entities' not in value:
        properties = value.get('properties')
        if (isinstance(properties, dict) and isinstance(properties.get('cameraSummary'), str)
                and isinstance(properties.get('entities'), list)):
            value = properties
    issues=[]
    if not isinstance(value,dict) or not isinstance(value.get('entities'),list):return value
    for entity_index,entity in enumerate(value['entities']):
        if not isinstance(entity,dict) or not isinstance(entity.get('frames'),list):continue
        valid=[]
        for frame_index,sample in enumerate(entity['frames']):
            if not isinstance(sample,dict):valid.append(sample);continue
            box = sample.get('bbox')
            context={'path':f'$.entities[{entity_index}].frames[{frame_index}].bbox',
                     'entityIndex':entity_index,'entityId':entity.get('id'),'assetIndices':entity.get('assetIndices'),
                     'frameIndex':sample.get('index'),'visible':sample.get('visible'),'value':deepcopy(box)}
            if (not isinstance(box,list) or len(box)!=4
                    or any(type(x) is not int or not 0<=x<=1000 for x in box)):
                issues.append({**context,'message':'bbox must follow the declared integer yxyx_1000 contract',
                               'expected':'[y_min,x_min,y_max,x_max], four integers in 0..1000'})
                continue
            y1,x1,y2,x2 = box
            y1,y2=sorted((y1,y2));x1,x2=sorted((x1,x2))
            ordered=[y1,x1,y2,x2]
            if ordered!=box and adjustments is not None:
                adjustments.append({**context,'before':box[:],'after':ordered,
                                    'reason':'ordered_declared_bbox_endpoints','coordinateConvention':'yxyx_1000'})
            if sample.get('visible') and (x1==x2 or y1==y2):
                issues.append({**context,'message':'visible bbox requires ordered nonempty yxyx_1000 bounds',
                               'expected':'0 <= y_min < y_max <= 1000; 0 <= x_min < x_max <= 1000'})
                continue
            sample['bbox'] = [x1/1000,y1/1000,x2/1000,y2/1000]
            valid.append(sample)
        entity['frames']=valid
    if issues:
        error=error_type(issues[0]['message']+' · '+json.dumps({'fieldIssues':issues[:4],'issueCount':len(issues)},ensure_ascii=False))
        error.field_issues=issues
        error.partial_mapping=value
        raise error
    return value


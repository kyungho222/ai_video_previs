"""Explicit provider coordinate conversion; no guessed units or axis order."""
from copy import deepcopy
import math


def normalize_verification_observations(value, *, bbox_format='xyxy', coordinate_space='normalized'):
    """Normalize explicit metadata or the caller's wire contract, never magnitude guesses."""
    result = deepcopy(value)
    notes = []
    if not isinstance(result, dict):
        return result, notes
    rows = result.get('observations')
    if isinstance(rows, dict):
        if all(isinstance(row, dict) and row.get('id', key) == key for key, row in rows.items()):
            rows = [dict(row, id=key) for key, row in rows.items()]
            result['observations'] = rows
            notes.append({'kind': 'id_keyed_observations'})
    if not isinstance(rows, list):
        return result, notes

    def number(v):
        if isinstance(v, str):
            v = float(v)
        if type(v) not in (int, float) or not math.isfinite(v):
            raise ValueError('nonfinite_or_nonnumeric_coordinate')
        return v

    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        original = deepcopy(row.get('bbox'))
        box = row.get('bbox')
        order = row.get('bboxFormat', result.get('bboxFormat', bbox_format))
        space = row.get('coordinateSpace', result.get('coordinateSpace', coordinate_space))
        declared_sources = {key: ('observation' if key in row else 'response' if key in result else 'server')
                            for key in ('bboxFormat','coordinateSpace')}
        operations = []
        try:
            if not isinstance(order, str) or not isinstance(space, str):
                raise ValueError('invalid_coordinate_metadata')
            order = order.strip().casefold()
            space = space.strip().casefold()
            space = {'0-1':'0..1', '0–1':'0..1', '0-100':'0..100',
                     '0–100':'0..100', '0-1000':'0..1000', '0–1000':'0..1000',
                     '%':'percent', 'percentage':'percent', 'px':'pixels'}.get(space, space)
            # Exactly one wrapper around four scalars has only one interpretation.
            # Multiple boxes or deeper nesting must remain unresolved.
            if (isinstance(box, list) and len(box) == 1 and isinstance(box[0], list)
                    and len(box[0]) == 4 and not any(isinstance(v, (list, dict)) for v in box[0])):
                box = box[0]
                operations.append('unwrap_single_bbox')
            if isinstance(box, dict):
                for keys in (('left', 'top', 'right', 'bottom'), ('x_min', 'y_min', 'x_max', 'y_max')):
                    if set(keys) == set(box):
                        box = [box[key] for key in keys]
                        order = 'xyxy'
                        break
            if not isinstance(box, list) or len(box) != 4:
                raise ValueError('invalid_bbox_shape')
            if any(isinstance(v, str) for v in box):
                operations.append('numeric_strings')
            a, b, c, d = [number(v) for v in box]
            if space in ('0..1000', '1000', 'normalized_1000') and any(v != int(v) for v in (a,b,c,d)):
                raise ValueError('integer_1000_contract_required')
            if order == 'yxyx':
                box = [b, a, d, c]
            elif order == 'xywh':
                if c < 0 or d < 0:
                    raise ValueError('negative_bbox_extent')
                box = [a, b, a+c, b+d]
            elif order == 'xyxy':
                box = [a, b, c, d]
            else:
                raise ValueError('undeclared_bbox_axis_order')
            if space in ('0..1000', '1000', 'normalized_1000'):
                box = [v/1000 for v in box]
            elif space in ('percent', '0..100'):
                box = [v/100 for v in box]
            elif space in ('pixel', 'pixels'):
                width = number(row.get('imageWidth', result.get('imageWidth')))
                height = number(row.get('imageHeight', result.get('imageHeight')))
                if width <= 0 or height <= 0:
                    raise ValueError('invalid_coordinate_image_size')
                box = [v/(width if i % 2 == 0 else height) for i, v in enumerate(box)]
            elif space not in ('normalized', '0..1'):
                raise ValueError('undeclared_coordinate_space')
            if not all(math.isfinite(v) and 0 <= v <= 1 for v in box):
                raise ValueError('coordinate_units_unknown_or_out_of_bounds')
            if row.get('visible') is True and (box[2] <= box[0] or box[3] <= box[1]):
                raise ValueError('unordered_or_empty_bbox')
            row['bbox'] = box
            # Converted rows must describe their current units, including on a
            # second normalization pass or when global metadata was supplied.
            row['bboxFormat'] = 'xyxy'
            row['coordinateSpace'] = 'normalized'
            if original != box:
                notes.append({'index': index, 'kind': 'coordinate_normalized',
                              'bboxFormat': order, 'coordinateSpace': space,
                              'originalBBox': original, 'normalizedBBox': deepcopy(box),
                              'outputFormat': 'xyxy', 'outputSpace': 'normalized',
                              'operations': operations + ['convert_declared_contract'],
                              'contractSource': declared_sources})
        except (ValueError, TypeError, OverflowError) as error:
            notes.append({'index': index, 'kind': 'coordinate_unconfirmed', 'reason': str(error),
                          'originalBBox': original, 'bboxFormat': order, 'coordinateSpace': space,
                          'expectedContract': {'bboxFormat':bbox_format,'coordinateSpace':coordinate_space}})
    return result, notes

def normalize_cached_hidden_boxes(value):
    """Upgrade legacy normalized observations without altering visible geometry."""
    if not isinstance(value, dict) or not isinstance(value.get('entities'), list):
        return value
    result = deepcopy(value)
    for entity in result.get('entities', []):
        if not isinstance(entity, dict) or not isinstance(entity.get('frames'), list):
            continue
        for sample in entity.get('frames', []):
            if not isinstance(sample, dict) or sample.get('visible') is not False:
                continue
            box = sample.get('bbox')
            if isinstance(box, list) and len(box) == 4 and all(
                    type(v) in (int, float) and 0 <= v <= 1 for v in box):
                sample['bbox'] = [0, 0, 0, 0]
    return result


def normalize_model_mapping(value, *, error_type=ValueError):
    """Convert the explicit model yxyx/1000 contract, never guess unknown units."""
    value = deepcopy(value)
    if isinstance(value, dict) and 'cameraSummary' not in value and 'entities' not in value:
        properties = value.get('properties')
        if (isinstance(properties, dict) and isinstance(properties.get('cameraSummary'), str)
                and isinstance(properties.get('entities'), list)):
            value = properties
    for entity in value.get('entities', []):
        for sample in entity.get('frames', []):
            box = sample.get('bbox')
            if (not isinstance(box,list) or len(box)!=4
                    or any(type(x) is not int or not 0<=x<=1000 for x in box)):
                raise error_type('bbox must follow the declared integer yxyx_1000 contract')
            y1,x1,y2,x2 = box
            if sample.get('visible') and (x1>=x2 or y1>=y2):
                raise error_type('visible bbox requires ordered nonempty yxyx_1000 bounds')
            sample['bbox'] = ([0, 0, 0, 0] if sample.get('visible') is False else
                              [x1/1000,y1/1000,x2/1000,y2/1000])
    return value


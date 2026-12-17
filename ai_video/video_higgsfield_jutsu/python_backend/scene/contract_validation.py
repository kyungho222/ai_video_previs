"""Shared, non-mutating validation for the JSON contract subset used by this service."""
import math
from copy import deepcopy


def contract_issues(value, schema, path='', *, allow_extra=False):
    issues = []
    def visit(v, spec, where):
        def fail(message):
            issues.append({'path':where, 'message':message, 'value':deepcopy(v),
                           'expected':deepcopy(spec),
                           **({'allowedValues':deepcopy(spec['enum'])} if 'enum' in spec else {})})
        expected = spec.get('type')
        types = expected if isinstance(expected,list) else [expected] if expected else []
        finite = type(v) in (int,float) and math.isfinite(v)
        matches = {'object':isinstance(v,dict),'array':isinstance(v,list),
                   'string':isinstance(v,str),'number':finite,'integer':type(v) is int,
                   'boolean':type(v) is bool,'null':v is None}
        if types and not any(matches.get(t,False) for t in types):
            fail('expected ' + '/'.join(types))
            return
        if 'enum' in spec and not any(type(v) is type(item) and v == item for item in spec['enum']):
            fail('unsupported value')
        if isinstance(v,dict):
            properties=spec.get('properties',{})
            for key in spec.get('required',[]):
                if key not in v:
                    issues.append({'path':where+'.'+key if where else key, 'message':'required field missing',
                                   'value':None, 'missing':True, 'expected':deepcopy(properties.get(key,{}))})
            for key,child in properties.items():
                if key in v:
                    visit(v[key],child,where+'.'+key if where else key)
            if not allow_extra and spec.get('additionalProperties') is False:
                for key in sorted(v.keys()-properties.keys(),key=str):
                    issues.append({'path':where+'.'+str(key) if where else str(key),'message':'unsupported field',
                                   'value':deepcopy(v[key]), 'allowedFields':list(properties)})
        elif isinstance(v,list):
            if not spec.get('minItems',0) <= len(v) <= spec.get('maxItems',math.inf):
                fail('array length outside allowed bounds')
            if isinstance(spec.get('items'),dict):
                for i,item in enumerate(v):
                    visit(item,spec['items'],f'{where}[{i}]')
        elif finite:
            if not spec.get('minimum',-math.inf) <= v <= spec.get('maximum',math.inf):
                fail('number outside allowed bounds')
            elif v <= spec.get('exclusiveMinimum',-math.inf) or v >= spec.get('exclusiveMaximum',math.inf):
                fail('number outside allowed bounds')
        elif isinstance(v,str):
            if not spec.get('minLength',0) <= len(v) <= spec.get('maxLength',math.inf):
                fail('text length outside allowed bounds')
    visit(value,schema,path)
    return issues


def preserve_optional_fields(source, target, schema, changes, path=''):
    """Retain schema-valid optional execution data, never unknown or malformed fields."""
    for key,spec in schema.get('properties',{}).items():
        if key not in source or key in target or key in schema.get('required',[]):continue
        where=f'{path}.{key}' if path else key
        if contract_issues(source[key],spec):
            changes.append(where+': invalid optional execution field excluded')
        else:
            target[key]=deepcopy(source[key])
            changes.append(where+': optional execution field preserved')


def execution_field_losses(source, target, schema, path='', *, _protected=False):
    """Detect lost valid contract fields by stable entity/track/shot identity."""
    issues=[]
    if isinstance(source,dict) and isinstance(target,dict):
        for key,spec in schema.get('properties',{}).items():
            if key not in source:continue
            where=f'{path}.{key}' if path else key
            if key not in target:
                if not contract_issues(source[key],spec):
                    issues.append({'kind':'execution_field_lost','path':where})
            else:issues.extend(execution_field_losses(source[key],target[key],spec,where,
                _protected=_protected or key not in schema.get('required',[])))
    elif isinstance(source,list) and isinstance(target,list) and schema.get('items',{}).get('type')=='object':
        for index,row in enumerate(source):
            if not isinstance(row,dict):continue
            keys=(['id'] if 'id' in row else ['subject','action','sourceBeat'] if 'subject' in row else
                  ['sourceBeat','start','end'] if 'camera' in row else [])
            candidates=[r for r in target if isinstance(r,dict) and all(r.get(k)==row.get(k) for k in keys)] if keys else target[index:index+1]
            if len(candidates)>1 and 'start' in row:
                exact=[r for r in candidates if r.get('start')==row.get('start') and r.get('end')==row.get('end')]
                candidates=exact or [r for r in candidates if r.get('start')==row.get('start')]
            if len(candidates)==1:issues.extend(execution_field_losses(row,candidates[0],schema['items'],f'{path}[{index}]',_protected=_protected))
            elif not contract_issues(row,schema['items']):
                issues.append({'kind':'execution_record_lost' if not candidates else 'execution_identity_unverified','path':f'{path}[{index}]','status':'unverified'})
    elif _protected and type(source) in (str,bool,int,float) and source!=target and not contract_issues(source,schema):
        issues.append({'kind':'execution_condition_changed','path':path,'before':deepcopy(source),'after':deepcopy(target)})
    return issues

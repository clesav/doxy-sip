# SPDX-License-Identifier: BSD-3-Clause

# Copyright (c) 2026 C. Savergne <csavergne@yahoo.com>

import dataclasses
import typing
import enum

from . import sip_struct
from . import dox_struct


def _find_dox_member(dox_klass, /, kind=None, name=None, predicate=None):
    member = None
    section = None
    if dox_klass is not None:
        for s in dox_klass.getElementsByTagName('sectiondef'):
            for m in s.getElementsByTagName('memberdef'):
                if kind is not None and m.attr('kind') != kind: continue
                if name is not None and m.child_text('name') != name: continue
                if predicate is not None and not predicate(m): continue
                member = m
                if s.attr('kind') == 'user-defined' and s.child_text('header'):
                    section = s

    return member, section


SLOT_MAPPING = {
    'or': '|',
    'and': '&',
    'xor': '^',
    'invert': '~',
    'add': '+',
    'sub': '-',
    'mul': '*',
    'truediv': '/',
    'mod': '%',
    'pos': '+',
    'neg': '-',
    'lshift': '<<',
    'rshift': '>>',
    'ior': '|=',
    'iand': '&=',
    'ixor': '^=',
    'iadd': '+=',
    'isub': '-=',
    'imul': '*=',
    'itruediv': '/=',
    'imod': '%=',
    'ilshift': '<<=',
    'irshift': '>>=',
    'call': '()',
    'getitem': '[]',
    'eq': '==',
    'ne': '!=',
    'lt': '<',
    'le': '<=',
    'gt': '>',
    'ge': '>=',
}

def _py_slot_to_cpp_name(py_slot_name):
    py_name = py_slot_name.strip('_')
    cpp_op = SLOT_MAPPING.get(py_name, None)
    if cpp_op is None:
        return None
    return 'operator' + cpp_op


_TAG_MARKER = '\\dox:'

def _parse_docstring(docstring):
    '''Parse the docstring and extract the marker if present and
    leave the rest of the docstring unchanged
    '''

    if docstring is None:
        return '', None

    if not docstring.text:
        return '', []

    tag = ''
    ds_lines = docstring.text.strip(' \t\r\n').split('\n')
    headlines = True
    textlines = []
    for line in ds_lines:
        if headlines and line.startswith(_TAG_MARKER):
            tag = line.replace(_TAG_MARKER, '').lstrip()
        else:
            headlines = False
            textlines.append(line)

    return tag, textlines


def merge_description(sip_docstring, dox_node):
    tag, sip_desc = _parse_docstring(sip_docstring)

    if dox_node is None:
        dox_desc = ''
    else:
        dox_desc = dox_struct.extract_description(dox_node)

    if sip_desc is None:
        if dox_desc:
            merged_desc = dox_desc
        else:
            merged_desc = None
    else:
        if dox_desc:
            if tag == 'prepend':
                merged_desc = dox_desc + [''] + sip_desc
            elif tag == 'append':
                merged_desc = sip_desc + [''] + dox_desc
            else: #discard
                merged_desc = sip_desc
        else:
            merged_desc = sip_desc

    return tag, merged_desc


#==============================================================================

@dataclasses.dataclass
class FunctionDeclaration:

    name: str|None = None #not for constructors
    signature: str = ''
    description: str|None = None
    arguments: list[tuple[str, str|None]] = dataclasses.field(default_factory=list)
    result: str|None = None
    default: bool = False #for constructors only
    is_abstract: bool = False
    is_static: bool = False
    is_virtual: bool = False
    is_special: bool = False
    ref_index: bool = False

    @property
    def documented(self):
        return self.description is not None or \
               any(a[1] is not None for a in self.arguments) or \
               self.result is not None


def _combine_arguments(sip_signature, dox_member, discard_no_desc):
    #Extract the argument declared names from the param nodes
    if dox_member is not None:
        dox_arg_declnames = [ n.child_text('declname') for n in dox_member.find_children('param')]

        #Extract the argument name and description node from the \param tags in the comment
        dox_arg_desc_map = {}
        for n_arg_list in dox_member.getElementsByTagName('parameterlist'):
            if n_arg_list.attr('kind') != 'param': continue
            for n_arg_name, n_arg_desc in zip(n_arg_list.getElementsByTagName('parameternamelist'),
                                              n_arg_list.getElementsByTagName('parameterdescription'),
                                              strict=True):
                name = n_arg_name.child_text('parametername')
                dox_arg_desc_map[name] = n_arg_desc

    else:
        dox_arg_declnames = []
        dox_arg_desc_map = {}

    #Combine the argument metadata from sip and dox into arg_descriptions
    arg_descriptions = []
    for ix, sip_arg in enumerate(sip_signature.args):
        #Replace the argument name in SIP if it's empty
        if sip_arg.name is not None:
            arg_name = sip_arg.name.name
        elif ix < len(dox_arg_declnames):
            arg_name = dox_arg_declnames[ix]
            if arg_name is not None:
                #Modify the signature to let the name appear
                sip_arg.name = sip_struct.CachedName(arg_name)
        else:
            arg_name = None

        if arg_name is not None:
            dox_arg_desc_node = dox_arg_desc_map.get(arg_name, None)
            if dox_arg_desc_node is not None:
                arg_desc = dox_struct.extract_single_line_description(dox_arg_desc_node)
                arg_descriptions.append((arg_name, arg_desc))
            elif not discard_no_desc:
                arg_descriptions.append((arg_name, None))

    return arg_descriptions


def combine_constructors(sip_spec, sip_klass, dox_klass):

    klass_name = sip_klass.py_name.name

    def ctor_match(ctor, m):

        if m.child_text('name') != dox_klass.child_text('compoundname'):
            return False

        dox_arg_sig = dox_struct.get_fct_arg_signature(m)
        if ctor.cpp_arg_signature != dox_arg_sig:
            return False

        return True

    ctor_decl_list = []
    for sip_ctor in sip_klass.ctors:
        if sip_ctor.access_specifier is sip_struct.AccessSpecifier.PRIVATE: continue

        ctor = sip_struct.SIP_Constructor(sip_spec, sip_klass, sip_ctor)

        ctor_decl = FunctionDeclaration()

        #Find the corresponding member node
        dox_ctor, group = _find_dox_member(dox_klass,
                                           kind='function',
                                           predicate=lambda m: ctor_match(ctor, m))

        #Description for the overload
        tag, merged_description = merge_description(ctor.docstring, dox_ctor)
        ctor_decl.description = merged_description

        #Try to fill in the missing argument name and description using Doxygen
        #Skip it if there is a docstring with a 'discard' tag
        ctor_decl.arguments = _combine_arguments(ctor.py_signature,
                                                 dox_ctor if tag != 'discard' else None,
                                                 ctor.docstring is not None)

        arg_sig = sip_struct.ctor_signature_as_doc(sip_spec, sip_klass, ctor)
        ctor_decl.signature = f'{klass_name}{arg_sig}'
        ctor_decl.default = ctor.is_default
        ctor_decl_list.append((ctor_decl, group))

    return ctor_decl_list


def combine_overload(sip_spec, sip_klass, overload, dox_klass):

    if overload.py_slot:
        sip_cpp_name = _py_slot_to_cpp_name(overload.py_name)
    else:
        sip_cpp_name = overload.cpp_name


    def overload_match(m):

        dox_name = m.child_text('name')
        if sip_cpp_name != dox_name:
            return False
        if overload.is_const != (m.attr('const') == 'yes'):
            return False
        if overload.is_static != (m.attr('static') == 'yes'):
            return False

        dox_result_sig = dox_struct.get_type_signature(m.find_child('type'))
        if overload.result_signature != dox_result_sig:
            return False

        dox_arg_sig = dox_struct.get_fct_arg_signature(m)
        if overload.cpp_arg_signature != dox_arg_sig:
            return False

        return True

    #Find the corresponding member node
    dox_member, group = _find_dox_member(dox_klass,
                                         kind='function',
                                         predicate=overload_match)

    fct_decl = FunctionDeclaration(name=overload.py_name)
    fct_decl.is_abstract = overload.is_abstract
    fct_decl.is_static = overload.is_static
    fct_decl.is_virtual = overload.is_virtual
    fct_decl.is_special = overload.py_slot is not None

    #Description for the overload
    tag, overload_description = merge_description(overload.docstring, dox_member)
    fct_decl.description = overload_description

    #Find the argument and result descriptions. Skip if the tag is 'discard'
    if tag != 'discard':
        fct_decl.arguments = _combine_arguments(overload.py_signature,
                                                dox_member,
                                                overload.docstring is not None)
        if dox_member is not None:
            #Find the description of the return value
            for n in dox_member.getElementsByTagName('simplesect'):
                if n.attr('kind') != 'return': continue
                fct_decl.result = dox_struct.extract_single_line_description(n)
                break
    else:
        fct_decl.arguments = _combine_arguments(overload.py_signature, None, True)

    arg_sig = sip_struct.ovr_signature_as_doc(sip_spec, sip_klass, overload)
    fct_decl.signature = f'{overload.py_name}{arg_sig}'

    return fct_decl, group


#==============================================================================

@dataclasses.dataclass
class EnumDeclaration:
    signature: str
    description: str|None
    members: list[tuple[str, str|None]]|None


def combine_enum(sip_enum, dox_enum):
    superclass = 'int'
    if sip_enum.base_type is sip_struct.EnumBaseType.ENUM:
        superclass = 'enum.Enum'
    elif sip_enum.base_type is sip_struct.EnumBaseType.FLAG:
        superclass = 'enum.Flag'
    elif sip_enum.base_type in (sip_struct.EnumBaseType.INT_ENUM, sip_struct.EnumBaseType.UINT_ENUM):
        superclass = 'enum.IntEnum'
    elif sip_enum.base_type is sip_struct.EnumBaseType.INT_FLAG:
        superclass = 'enum.IntFlag'

    sig = f'{sip_enum.py_name} ({superclass})'

    if dox_enum is None:
        enum_desc = None
    else:
        enum_desc = dox_struct.extract_description(dox_enum)

    members_decl = []
    for member in sip_enum.members:
        desc = None
        if dox_enum is not None:
            for dox_enum_value in dox_enum.find_children('enumvalue'):
                if dox_enum_value.child_text('name') == member.cpp_name:
                    desc = dox_struct.extract_description(dox_enum_value)
                    break
        members_decl.append((member.py_name.name, desc))

    return EnumDeclaration(sig, enum_desc, members_decl)


def combine_class_enum(sip_enum, dox_klass):
    enum_cpp_name = sip_enum.fq_cpp_name.base_name
    enum_match = lambda m : m.child_text('name') == enum_cpp_name
    dox_enum, _ = _find_dox_member(dox_klass, kind='enum', predicate=enum_match)
    return combine_enum(sip_enum, dox_enum)


#==============================================================================

@dataclasses.dataclass
class PropertyDeclaration:
    name: str
    type: str|None
    description: str|None


def combine_property(sip_spec, sip_klass, sip_prop):
    getter_member = None
    for m in sip_klass.members:
        if m.py_name.name == sip_prop.getter:
            getter_member = m
            break

    #Infer the property type from the getter result type
    result_type = None
    if getter_member:
        c = sip_struct.SIP_Callable(sip_spec, sip_klass, getter_member)
        for ovr in c.overloads:
            if not len(ovr.py_signature.args):
                result_type = sip_struct.signature_as_result_type_hint(sip_spec, ovr.py_signature)
                break

    _, description = _parse_docstring(sip_prop.docstring)

    return PropertyDeclaration(sip_prop.name.name, result_type, description)


#==============================================================================

@dataclasses.dataclass
class VariableDeclaration:
    name: str
    type_: str
    const: bool
    qualifiers : list[str]
    description : str|None


def combine_variable(sip_spec, sip_var, dox_var):
    var_type = sip_struct.fmt_argument_as_type_hint(sip_spec, sip_var.type, None, None)

    if dox_var is not None:
        description = dox_struct.extract_description(dox_var)
    else:
        description = None

    has_const_type = sip_var.type.is_const# and len(sip_var.type.derefs) == 0
    is_const = has_const_type and (sip_var.is_static or sip_var.scope is None)
    qualifiers = []
    if sip_var.no_setter or has_const_type:
        qualifiers.append('readonly')
    if sip_var.is_static:
        qualifiers.append('static')

    var_decl = VariableDeclaration(sip_var.py_name.name,
                                   var_type,
                                   is_const,
                                   qualifiers,
                                   description)

    return var_decl


def combine_class_variable(sip_spec, sip_var, dox_klass):
    var_cpp_name = sip_var.fq_cpp_name.base_name
    dox_var, group = _find_dox_member(dox_klass,
                                      kind='variable',
                                      predicate=lambda m: m.child_text('name') == var_cpp_name)
    var_decl = combine_variable(sip_spec, sip_var, dox_var)
    return var_decl, group


def combine_class_variables(sip_spec, sip_klass, dox_klass):
    var_decl_list = []
    for v in sip_spec.variables:
        if v.module is not sip_spec.module: continue
        if v.scope is not sip_klass: continue

        var_decl = combine_class_variable(sip_spec, v, dox_klass)
        var_decl_list.append(var_decl)

    return var_decl_list


#==============================================================================

class MemberType(enum.Enum):
    MULTI = enum.auto()
    CLASS = enum.auto()
    ENUM = enum.auto()
    CTOR = enum.auto()
    METH = enum.auto()
    PROP = enum.auto()
    CONST = enum.auto()
    VAR = enum.auto()


class _MemberDict(dict[MemberType, list[typing.Any]]):

    def append(self, mtype, member):
        if mtype not in self:
            self[mtype] = [member]
        else:
            self[mtype].append(member)


@dataclasses.dataclass
class GroupDeclaration:
    name: str|None
    type_: MemberType
    description: str|None = None
    members: _MemberDict = dataclasses.field(default_factory=_MemberDict)


@dataclasses.dataclass
class ClassDeclaration:
    name: str = ''
    is_namespace: bool = False
    is_abstract: bool = False
    description: str|None = None
    supers: list[str] = dataclasses.field(default_factory=list)
    subclasses: list['ClassDeclaration'] = dataclasses.field(default_factory=list)
    groups: dict[str,GroupDeclaration] = dataclasses.field(default_factory=dict)
    members: _MemberDict = dataclasses.field(default_factory=_MemberDict)


    def add_member_decl(self, member_decl, group, mtype=None):
        if group:
            name = group.child_text('header')
            if name in self.groups:
                group_decl = self.groups[name]
                group_decl.members.append(mtype, member_decl)
                if group_decl.type_ != MemberType.MULTI and group_decl.type_ != mtype:
                    self.members[group_decl.type_].remove(group_decl)
                    group_decl.type_ = MemberType.MULTI
            else:
                group_decl = GroupDeclaration(name, mtype)
                group_decl.description = dox_struct.parse_dox_description(group.find_child('description'))
                group_decl.type_ = mtype
                group_decl.members.append(mtype, member_decl)
                self.groups[name] = group_decl
                self.members.append(mtype, group_decl)
        else:
            self.members.append(mtype, member_decl)


def _find_matching_dox_class(domain, sip_klass, kind):
    kinds = []
    if kind in ('any', 'class_like'):
        kinds.extend(('class', 'struct', 'union'))
    if kind in ('any', 'namespace'):
        kinds.append('namespace')

    #Use the class C++ name, with the global scope stripped
    klass_fq_cpp_name = sip_klass.iface_file.fq_cpp_name.cpp_stripped(-1)
    dox_klass = dox_struct.get_dox_class(domain, klass_fq_cpp_name, kinds)
    return dox_klass



class _MemberFilter:

    _MEMBER_FILTERS = frozenset(('', 'all', 'undoc', 'special', 'private'))

    def __init__(self, filters):
        filters = frozenset(filters)
        if not filters.issubset(self._MEMBER_FILTERS):
            raise ValueError('Member filters "%s" invalid' % ','.join(filters.difference(self._MEMBER_FILTERS)))

        gen_all = 'all' in filters
        self._gen_undoc = gen_all or 'undoc' in filters
        self._gen_special = gen_all or 'special' in filters
        self._gen_private = gen_all or 'private' in filters

    def gen_sub_type(self, sub_type):
        return self._gen_private or \
               sub_type.py_name is None or \
               not sub_type.py_name.name.startswith('_')

    def gen_group(self, group):
        return self._gen_private or not group.child_text('header').startswith('_')

    def gen_constructor(self, ctor_decl):
        return self._gen_undoc or ctor_decl.documented

    def gen_method(self, fct_decl):
        if fct_decl.name.startswith('__') and fct_decl.name.endswith('__'):
            return self._gen_special and \
                   (self._gen_undoc or fct_decl.documented)
        else:
            return (self._gen_private or not fct_decl.name.startswith('_')) and \
                   (self._gen_undoc or fct_decl.documented)

    def gen_property(self, prop_decl):
        return (self._gen_private or not prop_decl.name.startswith('_')) and \
               (self._gen_undoc or prop_decl.description is not None)

    def gen_attribute(self, var_decl):
        return (self._gen_private or not var_decl.name.startswith('_')) and \
               (self._gen_undoc or var_decl.description is not None)


def combine_class(sip_spec, domain, sip_klass, member_filters):
    is_namespace = (sip_klass.class_key is None)

    dox_klass = _find_matching_dox_class(domain,
                                         sip_klass,
                                         'namespace' if is_namespace else 'class_like')

    decl = ClassDeclaration()
    decl.name = sip_struct.get_scoped_py_name(sip_klass)
    decl.is_namespace = is_namespace
    decl.is_abstract = sip_klass.is_abstract
    _, decl.description = merge_description(sip_klass.docstring, dox_klass)
    decl.supers = sip_struct.render_superclasses(sip_spec, sip_klass)

    if member_filters is None:
        return decl

    filt = _MemberFilter(member_filters)

    #Combine the sub-classes
    for k in sip_spec.classes:
        if k.scope != sip_klass: continue
        if not filt.gen_sub_type(k): continue
        sc_decl = combine_class(sip_spec, domain, k, member_filters)
        decl.subclasses.append(sc_decl)

    #Combine the sub-enums
    for e in sip_spec.enums:
        if e.scope is not sip_klass: continue
        if not filt.gen_sub_type(e): continue
        _, group = _find_dox_member(dox_klass, name=e.py_name.name)
        if group and not filt.gen_group(group): continue
        enum_decl = combine_class_enum(e, dox_klass)
        decl.add_member_decl(enum_decl, group, MemberType.ENUM)

    #Combine the constructors
    ctor_decl_list = combine_constructors(sip_spec, sip_klass, dox_klass)
    ctor_all_defaults = all(c.default for c, _ in ctor_decl_list)
    for ctor_decl, group in ctor_decl_list:
        if ctor_all_defaults and not filt.gen_constructor(ctor_decl): continue
        if group and not filt.gen_group(group): continue
        decl.add_member_decl(ctor_decl, group, MemberType.CTOR)

    #Combine the methods
    #Tracks which group(s) the overloads are member of.
    #If they are all in the same group, then the first one gets the ref index, otherwise none gets it
    for sip_method in reversed(sip_klass.members):
        c = sip_struct.SIP_Callable(sip_spec, sip_klass, sip_method)
        first_overload = None
        groups = set()
        for overload in c.overloads:
            fct_decl, group = combine_overload(sip_spec, sip_klass, overload, dox_klass)
            if not filt.gen_method(fct_decl): continue
            if group and not filt.gen_group(group): continue
            group_name = group.child_text('header') if group else None
            groups.add(group_name)
            decl.add_member_decl(fct_decl, group, MemberType.METH)
            if first_overload is None:
                first_overload = fct_decl

        if len(groups) == 1:
            first_overload.ref_index = True

    #Combine the properties, no grouping
    for p in sip_klass.properties:
        prop_decl = combine_property(sip_spec, sip_klass, p)
        if not filt.gen_property(prop_decl): continue
        decl.add_member_decl(ctor_decl, None, MemberType.PROP)

    #Combine the variables
    for var_decl, group in combine_class_variables(sip_spec, sip_klass, dox_klass):
        if not filt.gen_attribute(var_decl): continue
        if group and not filt.gen_group(group): continue
        mtype = MemberType.CONST if var_decl.const else MemberType.VAR
        decl.add_member_decl(var_decl, group, mtype)

    return decl

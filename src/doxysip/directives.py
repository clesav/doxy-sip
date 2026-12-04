# SPDX-License-Identifier: BSD-3-Clause

# Copyright (c) 2026 C. Savergne <csavergne@yahoo.com>


import os
from sphinx.directives import SphinxDirective, ObjectDescription
from sphinx.util.docutils import switch_source_input
from sphinx.util.parsing import nested_parse_to_nodes
from docutils.statemachine import StringList
from docutils.parsers.rst import directives
from sphinx.util import logging
from sphinx import addnodes
from sphinx.domains.python import PyVariable, PyMethod
from . import sip_struct
from . import dox_struct
from . import combiner


LOGGER = logging.getLogger('doxysip')

INDENT = " " * 3


def _yield_indented_lines(lines, indent):
    for line in lines:
        if line.strip():
            yield indent + line
        else:
            yield ""


def _add_lines_to_result(lines, result, indent):
    for line in lines:
        if line.strip():
            result.append(indent + line)
        else:
            result.append('')


def _render_docstring(docstring):
    if docstring is None:
        return []
    s = docstring if isinstance(docstring, str) else docstring.text
    s = s.strip(' \n')
    return [s]


def _parse_generated_content(state, lines):
    if not lines:
        return []

    content = StringList(lines)
    with switch_source_input(state, content):
        return nested_parse_to_nodes(state, content)


class SIPSpecificationDirective(SphinxDirective):

    has_content = True
    required_arguments = 1

    def run(self):
        mod_name = self.arguments[0]
        sip_data = self.env.domaindata['sip']
        sip_project_dir = self.env.app.config.sip_toml_project
        d = os.path.join(self.env.app.confdir, sip_project_dir)
        d = os.path.normpath(d)

        self.env.current_document['sip:spec'] = None

        try:
            sip_spec = sip_struct.get_sip_spec(sip_data, d, mod_name)
        except sip_struct.UserException as e:

            text = '\n  '.join(e.text.split('\n'))
            msg = f'SIP errors while parsing spec file for module "{mod_name}":\n  {text}'
            raise self.error(msg) from None

        except Exception as e:
            msg = f'Error while reading spec file for module "{mod_name}": {e}'
            raise self.error(msg) from None

        self.env.current_document['sip:spec'] = sip_spec

        mod_lines = [
            '.. py:currentmodule:: ' + sip_spec.module.fq_py_name.name,
            ''
        ]
        return _parse_generated_content(self.state, mod_lines)


class _SIPDirectiveMixin:

    def _generate_error(self, message):
        lines = [
            ".. error::",
            "",
            f"   `{self.name}`: {message}",
            "",
        ]

        nodes = _parse_generated_content(self.state, lines)
        return nodes


    def _get_loaded_spec(self):
        if 'sip:spec' not in self.env.current_document:
            raise self.error("A SIP directive should be preceded by a `sip:currentmodule` directive.")

        sip_spec = self.env.current_document['sip:spec']
        if sip_spec is None:
            raise self.debug('SIP module loading failed, skipping directive ' + self.name)

        self.sip_spec = sip_spec


    def _find_matching_dox_class(self, sip_klass, kind):
        kinds = []
        if kind in ('any', 'class_like'):
            kinds.extend(('class', 'struct', 'union'))
        if kind in ('any', 'namespace'):
            kinds.append('namespace')

        #Use the class C++ name, with the global scope stripped
        klass_fq_cpp_name = sip_klass.iface_file.fq_cpp_name.cpp_stripped(-1)
        dox_klass = dox_struct.get_dox_class(self.env.domains['sip'], klass_fq_cpp_name, kinds)
        return dox_klass


class SIPModuleDirective(SphinxDirective, _SIPDirectiveMixin):

    has_content = True

    def run(self):
        #Get the currently loaded SIP specification
        if err_nodes := self._get_loaded_spec():
            return err_nodes

        sip_mod = self.sip_spec.module

        mod_lines = [
            '.. py:module:: ' + sip_mod.fq_py_name.name,
            ''
        ]

        LOGGER.debug('SIP - Loaded module ' + sip_mod.fq_py_name.name)

        if len(self.content):
            _add_lines_to_result(self.content.data, mod_lines, '   ')
        elif sip_mod.docstring is not None:
            docstring_lines = sip_struct.render_docstring(sip_mod.docstring)
            _add_lines_to_result(docstring_lines, mod_lines, '   ')

        nodes = _parse_generated_content(self.state, mod_lines)

        return nodes


#==============================================================================

class _AutoGenOptions:

    OPTION_SPEC = {
        'members': directives.unchanged,
        'no-header': directives.flag,
        'no-doc': directives.flag,
    }

    def __init__(self, options):
        self.gen_header = 'no-header' not in options
        self.gen_members = 'members' in options
        self.gen_doc = 'no-doc' not in options

        filt_opt = options.get('members', '')
        if filt_opt:
            self.member_filters = set(v.strip(' \n') for v in filt_opt.split(','))
        else:
            self.member_filters = set()


class _SIPAutoGenDirectiveMixin(_SIPDirectiveMixin):

    has_content = True

    def init_autogen(self):
        source, lineno = self.get_source_info()
        LOGGER.debug('[doxysip] %s:%s: input:\n%s', source, lineno, self.block_text)

        #Get the currently loaded SIP specification
        self._get_loaded_spec()

        self.sip_options = _AutoGenOptions(self.options)


    def render_class(self, sip_klass):
        klass_decl = combiner.combine_class(self.sip_spec,
                                            self.env.domains['sip'],
                                            sip_klass,
                                            self.sip_options.member_filters)

        return self._generate_class(klass_decl)


    def _generate_class(self, klass_decl):
        indent = INDENT if self.sip_options.gen_header else ''
        klass_lines = []

        if self.sip_options.gen_header:
            klass_lines.extend(self._yield_class_header(klass_decl))

        #Add the class description by combining the doxygen description and the SIP docstring
        if self.sip_options.gen_doc:
            if klass_decl.description:
                _add_lines_to_result(klass_decl.description, klass_lines, indent)
                klass_lines.append("")

        if not self.sip_options.gen_members:
            return klass_lines

        #Render the sub-classes
        if klass_decl.subclasses:
            klass_lines.append(f"{indent}**Sub-types**:")
            klass_lines.append("")
            for subklass_decl in klass_decl.subclasses:
                subklass_lines = self._generate_class(subklass_decl)
                subklass_lines.append("")
                _add_lines_to_result(subklass_lines, klass_lines, indent + INDENT)

        #Render the groups of members with heterogeneous types
        for group in klass_decl.groups.values():
            if group.type_ != combiner.MemberType.MULTI: continue
            group_lines = self._generate_group(group)
            _add_lines_to_result(group_lines, klass_lines, indent)

        #Render the members
        member_lines = list(self._generate_members(klass_decl.members, True))
        _add_lines_to_result(member_lines, klass_lines, indent)

        return klass_lines


    def _generate_members(self, members, gen_headers):
        lines = []
        indent = INDENT if gen_headers else ""

        sub_enums = members.get(combiner.MemberType.ENUM, [])
        if sub_enums and gen_headers:
            lines.extend(("**Enumerations**:", ""))
        for decl in sub_enums:
            if isinstance(decl, combiner.GroupDeclaration):
                enum_lines = self._generate_group(decl)
            else:
                enum_lines = list(self._yield_enum(decl))
            _add_lines_to_result(enum_lines, lines, indent)

        #Add the constructors
        ctors = members.get(combiner.MemberType.CTOR, [])
        if ctors and gen_headers:
            lines.extend(("**Constructors**:", ""))
        for decl in ctors:
            if isinstance(decl, combiner.GroupDeclaration):
                ctor_lines = self._generate_group(decl)
            else:
                ctor_lines = list(self._yield_constructor(decl))
            _add_lines_to_result(ctor_lines, lines, indent)

        #Add the methods
        methods = members.get(combiner.MemberType.METH, [])
        if methods and gen_headers:
            lines.extend(("**Methods**:", ""))
        for decl in methods:
            if isinstance(decl, combiner.GroupDeclaration):
                method_lines = self._generate_group(decl)
            else:
                method_lines = list(self._yield_method(decl, "", not decl.ref_index))
            _add_lines_to_result(method_lines, lines, indent)

        #Add the properties
        props = members.get(combiner.MemberType.PROP, [])
        if props and gen_headers:
            lines.extend(("**Properties**:", ""))
        for decl in props:
            property_lines = list(self._yield_property(decl))
            _add_lines_to_result(property_lines, lines, indent)

        #Add the constants
        vars_const = members.get(combiner.MemberType.CONST, [])
        if vars_const and gen_headers:
            lines.extend(("**Constants**:", ""))
        for decl in vars_const:
            if isinstance(decl, combiner.GroupDeclaration):
                var_lines = self._generate_group(decl)
            else:
                var_lines = list(self._yield_variable(decl))
            _add_lines_to_result(var_lines, lines, indent)

        #Add the variables
        vars_noconst = members.get(combiner.MemberType.VAR, [])
        if vars_noconst and gen_headers:
            lines.extend(("**Variables**:", ""))
        for decl in vars_noconst:
            if isinstance(decl, combiner.GroupDeclaration):
                var_lines = self._generate_group(decl)
            else:
                var_lines = list(self._yield_variable(decl))
            _add_lines_to_result(var_lines, lines, indent)

        return lines


    def _yield_class_header(self, decl):
        yield f".. py:class:: {decl.name}"
        if decl.is_abstract:
            yield f"{INDENT}:abstract:"
        yield ""

        if decl.supers:
            yield f"{INDENT}**inherits** " + " , ".join(f":py:class:`{sc}`" for sc in decl.supers)
            yield ""


    def _generate_group(self, group):
        lines = [f"**{group.name}**:", ""]

        if group.description:
            _add_lines_to_result(group.description, lines, INDENT)
            lines.append("")

        gen_headers = (group.type_ == combiner.MemberType.MULTI)
        member_lines = list(self._generate_members(group.members, gen_headers))
        _add_lines_to_result(member_lines, lines, INDENT)

        lines.append("")

        return lines


    def _yield_enum(self, decl):
        yield ".. py:class:: " + decl.signature
        yield ""
        if decl.description:
            yield from _yield_indented_lines(decl.description, INDENT)
            yield ""
        yield f"{INDENT}**Enumeration values:**"
        yield ""
        for name, desc in decl.members:
            yield f"{INDENT}.. py:attribute:: " + name
            yield ""
            if desc is not None:
                yield from _yield_indented_lines(desc, INDENT * 2)
                yield ""


    def render_constructors(self, sip_klass, dox_klass):
        lines = []
        for ctor_decl, _ in combiner.combine_constructors(self.sip_spec, sip_klass, dox_klass):
            lines.extend(self._yield_constructor(ctor_decl))
        return lines


    def _yield_constructor(self, ctor_decl):
        yield f".. sip:method:: {ctor_decl.signature}"
        yield f"{INDENT}:_autogen:"
        yield f"{INDENT}:no-index:"
        yield ""

        if ctor_decl.description:
            yield from _yield_indented_lines(ctor_decl.description, INDENT)
            yield ""

        for arg_name, arg_desc in ctor_decl.arguments:
            param_line = f"{INDENT}:param {arg_name}:"
            if arg_desc:
                param_line += f" {arg_desc}"
            yield param_line
        yield ""


    def render_method(self, sip_klass, dox_klass, sip_member):
        first = True
        lines = []
        for overload in sip_member.overloads:
            fct_decl, _ = combiner.combine_overload(self.sip_spec, overload, dox_klass)
            sig_prefix = sip_struct.get_scoped_py_name(sip_klass) + '.'
            ovr_lines = list(self._yield_method(fct_decl, sig_prefix, not first))
            _add_lines_to_result(ovr_lines, lines, '')
            first = False

        return lines


    def _yield_method(self, fct_decl, sig_prefix, no_index):
            yield f".. sip:method:: {sig_prefix}{fct_decl.signature}"
            yield f"{INDENT}:_autogen:"
            if no_index:
                yield f"{INDENT}:no-index:"

            qualifiers = []
            if fct_decl.is_static:
                qualifiers.append('static')
            if fct_decl.is_virtual:
                qualifiers.append('virtual')
            if fct_decl.is_abstract:
                qualifiers.append('abstract')
            if qualifiers:
                yield f"{INDENT}:_qualifiers: " + ','.join(qualifiers)
            yield ""

            if fct_decl.description:
                yield from _yield_indented_lines(fct_decl.description, INDENT)
                yield ""

            for arg_name, arg_desc in fct_decl.arguments:
                param_line = f"{INDENT}:param {arg_name}:"
                if arg_desc is not None:
                    param_line += " " + arg_desc
                if arg_desc or not fct_decl.is_special:
                    yield param_line

            if fct_decl.result:
                yield f"{INDENT}:return: {fct_decl.result}"

            yield ""


    def _yield_property(self, prop_decl):
        yield f".. py:property:: {prop_decl.name}"
        if prop_decl.type:
            yield f"{INDENT}:type: {prop_decl.type}"
        yield ""
        if prop_decl.description:
            yield from _yield_indented_lines(prop_decl.description, INDENT)
            yield ""


    def _yield_variable(self, var_decl):
        yield f".. sip:variable:: {var_decl.name}"
        yield f"{INDENT}:_autogen:"
        yield f"{INDENT}:_type: {var_decl.type_}"
        if not var_decl.const and var_decl.qualifiers:
            yield f"{INDENT}:_qualifiers: " + ','.join(var_decl.qualifiers)
        yield ""
        if var_decl.description:
            yield from _yield_indented_lines(var_decl.description, INDENT)
            yield ""


#==============================================================================

class SIPClassDirective(SphinxDirective, _SIPAutoGenDirectiveMixin):
    '''Directive to document a class.
    '''

    required_arguments = 1
    has_content = True
    option_spec = _AutoGenOptions.OPTION_SPEC

    def run(self):
        self.init_autogen()

        klass_name = self.arguments[0]

        #Get the wrapped class object from the specification
        sip_klass = sip_struct.find_sip_klass(self.sip_spec, klass_name)
        if sip_klass is None or sip_klass.class_key is None:
            return self._generate_error(f'No class {klass_name} in SIP spec')

        klass_lines = self.render_class(sip_klass)

        _add_lines_to_result(self.content.data, klass_lines, INDENT)

        return _parse_generated_content(self.state, klass_lines)


class SIPNamespaceDirective(SphinxDirective, _SIPAutoGenDirectiveMixin):
    '''Directive to document a namespace.
    Namespace in SIP bindings are just classes so we generate the nodes just like a class.
    Simply to denote the difference, we tweak in the resulting nodes to insert a
    qualifier "[namespace]" before the first content node (which is the "class" keyword)
    '''

    required_arguments = 1
    has_content = True
    option_spec = _AutoGenOptions.OPTION_SPEC

    def run(self):
        self.init_autogen()

        ns_name = self.arguments[0]

        sip_NS = sip_struct.find_sip_klass(self.sip_spec, ns_name)
        if sip_NS is None or sip_NS.class_key is not None:
            return self._generate_error(f'No namespace {ns_name} in SIP spec')

        lines = self.render_class(sip_NS)

        _add_lines_to_result(self.content.data, lines, INDENT)

        nodes = _parse_generated_content(self.state, lines)

        node_desc_sig = nodes[1][0]
        assert isinstance(node_desc_sig, addnodes.desc_signature)

        node_desc_sig.insert(0, addnodes.desc_annotation(text='[namespace]'))

        return nodes


class SIPEnumDirective(SphinxDirective, _SIPAutoGenDirectiveMixin):
    '''Directive to document a global enumeration.
    '''

    required_arguments = 1
    has_content = True

    def run(self):
        self.init_autogen()

        enum_name = self.arguments[0]

        #Get the wrapped class object from the specification
        sip_enum = sip_struct.find_sip_enum(self.sip_spec, enum_name)
        if sip_enum is None:
            return self._generate_error(f'No enumeration {enum_name} in SIP spec')

        enum_fq_cpp_name = sip_enum.fq_cpp_name.cpp_stripped(-1)
        dox_enum = dox_struct.get_dox_enum(self.env.domains['sip'], enum_fq_cpp_name)
        decl = combiner.combine_enum(sip_enum, dox_enum)
        enum_lines = list(self._yield_enum(decl))

        _add_lines_to_result(self.content.data, enum_lines, INDENT)

        nodes = _parse_generated_content(self.state, enum_lines)

        return nodes


class SIPPropertyDirective(SphinxDirective, _SIPAutoGenDirectiveMixin):
    '''Directive to document a property.
    '''

    required_arguments = 1
    has_content = True

    def run(self):
        self.init_autogen()

        prop_name = self.arguments[0]

        #Get the wrapped class object from the specification
        sip_klass, sip_prop = sip_struct.find_sip_property(self.sip_spec, prop_name)
        if sip_prop is None:
            return self._generate_error(f'No class property {prop_name} in SIP spec')

        lines = list(self._generate_property(sip_klass, sip_prop))

        _add_lines_to_result(self.content.data, lines, INDENT)

        nodes = _parse_generated_content(self.state, lines)

        return nodes


class SIPMethodDirective(PyMethod, _SIPAutoGenDirectiveMixin):
    '''Directive to document a class method or constructor.
    '''

    option_spec = ObjectDescription.option_spec.copy()
    option_spec.update({
        '_autogen': directives.flag,
        '_qualifiers': lambda x: [ v.strip() for v in x.split(',') ],
    })

    def get_signature_prefix(self, sig):
        qualifiers = self.options.get('_qualifiers', ())
        if qualifiers:
            qual_text = '[' + ', '.join(qualifiers) + ']'
            return [ addnodes.desc_sig_keyword(text=qual_text), addnodes.desc_sig_space() ]
        else:
            return []

    def run(self):
        self.init_autogen()

        if '_autogen' not in self.options:
            sip_finding = sip_struct.find_sip_method(self.sip_spec, self.arguments[0])
            if sip_finding is None:
                return self._generate_error("Unknown method: " + self.arguments[0])

            dox_klass = self._find_matching_dox_class(sip_finding[1], 'class_like')

            if sip_finding[0]: #constructor
                lines = list(self.render_constructors(sip_finding[1], dox_klass))
            else: #regular method
                member = sip_struct.SIP_Callable(self.sip_spec, sip_finding[1], sip_finding[2])
                lines = list(self.render_method(sip_finding[1], dox_klass, member))

            _add_lines_to_result(self.content.data, lines, "   ")
            nodes = _parse_generated_content(self.state, lines)
            return nodes

        else:
            return super().run()


class SIPVariableDirective(PyVariable, _SIPDirectiveMixin):

    option_spec = ObjectDescription.option_spec.copy()
    option_spec.update({
        '_autogen': directives.flag,
        '_type' : directives.unchanged,
        '_const': directives.flag,
        '_qualifiers': lambda x: [ v.strip() for v in x.split(',') ],
    })

    def get_signature_prefix(self, sig):
        if '_const' in self.options:
            qualifiers = ('const',)
        else:
            qualifiers = self.options.get('_qualifiers', ())

        if qualifiers:
            qual_text = '[' + ', '.join(qualifiers) + ']'
            return [ addnodes.desc_sig_keyword(text=qual_text), addnodes.desc_sig_space() ]
        else:
            return []

    def run(self):
        if '_autogen' not in self.options:
            #This is a manual directive

            #Get the currently loaded SIP specification
            if err_nodes := self._get_loaded_spec():
                return err_nodes

            #Find the variable
            var_name = self.arguments[0]
            sip_var = sip_struct.find_sip_variable(self.sip_spec, var_name)
            if not sip_var:
                return self._generate_error("Unknown variable name: " + var_name)

            if sip_var.scope is None:
                #Global variable
                var_base_cpp_name = sip_var.fq_cpp_name.base_name
                dox_var = dox_struct.get_dox_variable(self.env.domains['sip'], var_base_cpp_name)
                var_decl = combiner.combine_variable(self.sip_spec, sip_var, dox_var)
            else:
                #Class/namespace variable
                dox_klass = self._find_matching_dox_class(sip_var.scope, 'any')
                var_decl = combiner.combine_class_variable(self.sip_spec, sip_var, dox_klass)

            return self._run_from_declaration(var_decl)

        else:

            if '_type' in self.options:
                self.options['type'] = self.options['_type']

            return super().run()

    def _run_from_declaration(self, var_decl):
        self.arguments = [var_decl.name]

        if var_decl.description:
            self.content = StringList(var_decl.description + ['']) + self.content

        self.options['type'] = var_decl.type_
        if var_decl.const:
            self.options['_const'] = None
        self.options['_qualifiers'] = var_decl.qualifiers

        return super().run()


class SIPMacroConstantDirective(SIPVariableDirective):

    required_arguments = 1
    optional_arguments = 1
    option_spec = ObjectDescription.option_spec.copy()

    def run(self):
        #Get the currently loaded SIP specification
        if err_nodes := self._get_loaded_spec():
            return err_nodes

        if len(self.arguments) == 2:
            var_name, macro_name = self.arguments
        else:
            var_name = macro_name = self.arguments[0]

        #Find the variable
        sip_var = sip_struct.find_sip_variable(self.sip_spec, var_name)
        if not sip_var:
            return self._generate_error("Unknown variable name: " + var_name)
        if sip_var.scope is not None:
            return self._generate_error("Class macro-constants not supported")

        #Find the macro definition
        dox_macro = dox_struct.get_dox_macro(self.env.domains['sip'], macro_name)
        if dox_macro is None:
            return self._generate_error(f'Unknown macro name: "{macro_name}"')

        var_decl = combiner.combine_variable(self.sip_spec, sip_var, dox_macro)

        return self._run_from_declaration(var_decl)

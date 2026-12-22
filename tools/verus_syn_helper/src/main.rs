//! `verus_syn`-backed parser helper for the pinned Verus image.

use proc_macro2::{Delimiter, TokenStream, TokenTree};
use quote::ToTokens;
use serde::Serialize;
use std::collections::{BTreeMap, BTreeSet};
use std::env;
use std::fs;
use std::path::Path;
use verus_syn::{Attribute, FnMode, ImplItem, Item, ReturnType, Signature, TraitItem};

const MODES: &[&str] = &[
    "elements",
    "units",
    "callgraph",
    "tokens",
    "constructs",
    "bindings",
    "regions",
];

#[derive(Clone, Debug, Serialize)]
struct Span {
    file: String,
    first_line: usize,
    last_line: usize,
}

#[derive(Clone, Debug)]
struct Token {
    text: String,
    line: usize,
    column: usize,
    start: usize,
    end: usize,
    literal: bool,
}

#[derive(Clone, Debug)]
struct Function {
    name: String,
    qualified_name: String,
    mode: String,
    span: Span,
    start_token: usize,
    signature_end: usize,
    body_start: Option<usize>,
    end_token: usize,
    inside_verus: bool,
    context: String,
}

#[derive(Serialize)]
struct ErrorRecord {
    kind: String,
    file: String,
    message: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    element: Option<String>,
}

#[derive(Clone, Serialize)]
struct Element {
    qualified_name: String,
    kind: String,
    tokens: Vec<String>,
    span: Span,
    semantics_complete: bool,
}

#[derive(Debug)]
struct ExtractionFailure {
    kind: String,
    element: Option<String>,
    message: String,
}

#[derive(Serialize)]
struct Unit {
    qualified_name: String,
    kind: String,
    span: Span,
    compilation_unit: String,
    inside_verus: Option<bool>,
}

#[derive(Clone, Debug, Ord, PartialOrd, Eq, PartialEq, Serialize)]
struct Edge {
    caller: String,
    callee: String,
    kind: String,
}

#[derive(Serialize)]
struct TokenRecord {
    text: String,
    kind: String,
    file: String,
    line: usize,
    column: usize,
    enclosing_unit: String,
    literal: bool,
}

#[derive(Serialize)]
struct Construct {
    kind: String,
    span: Span,
    enclosing_unit: String,
    markers: Vec<String>,
}

#[derive(Serialize)]
struct Binding {
    binding_id: String,
    name: String,
    role: String,
    span: Span,
    qualified_name: String,
}

#[derive(Serialize)]
struct Dependency {
    declaration: String,
    depends_on: String,
}

#[derive(Serialize)]
struct Region {
    region_id: String,
    span: Span,
    declarations: Vec<String>,
    dependencies: Vec<Dependency>,
    fixed_positions: Vec<String>,
}

#[derive(Serialize)]
struct PackageRecord {
    qualified_name: String,
    spec_file: String,
    body_file: Option<String>,
    spec_callees: Vec<String>,
    body_callees: Vec<String>,
    enclosing_node: Option<String>,
}

fn is_ident_start(ch: char) -> bool {
    ch == '_' || ch.is_ascii_alphabetic()
}

fn is_ident_continue(ch: char) -> bool {
    ch == '_' || ch.is_ascii_alphanumeric()
}

fn lex(source: &str) -> Result<Vec<Token>, String> {
    let bytes = source.as_bytes();
    let mut tokens = Vec::new();
    let (mut i, mut line, mut column) = (0, 1, 1);
    while i < bytes.len() {
        let ch = source[i..].chars().next().ok_or("invalid UTF-8 boundary")?;
        let width = ch.len_utf8();
        if ch.is_whitespace() {
            if ch == '\n' {
                line += 1;
                column = 1;
            } else {
                column += 1;
            }
            i += width;
            continue;
        }
        if source[i..].starts_with("//") {
            while i < bytes.len() && bytes[i] != b'\n' {
                i += 1;
                column += 1;
            }
            continue;
        }
        if source[i..].starts_with("/*") {
            let mut depth = 1usize;
            i += 2;
            column += 2;
            while i < bytes.len() && depth > 0 {
                if source[i..].starts_with("/*") {
                    depth += 1;
                    i += 2;
                    column += 2;
                } else if source[i..].starts_with("*/") {
                    depth -= 1;
                    i += 2;
                    column += 2;
                } else {
                    let current = source[i..].chars().next().ok_or("invalid comment")?;
                    i += current.len_utf8();
                    if current == '\n' {
                        line += 1;
                        column = 1;
                    } else {
                        column += 1;
                    }
                }
            }
            if depth != 0 {
                return Err("unterminated block comment".to_owned());
            }
            continue;
        }
        let start = i;
        let start_line = line;
        let start_column = column;
        if is_ident_start(ch) {
            i += width;
            column += 1;
            while i < bytes.len() {
                let current = source[i..].chars().next().ok_or("invalid identifier")?;
                if !is_ident_continue(current) {
                    break;
                }
                i += current.len_utf8();
                column += 1;
            }
            tokens.push(Token {
                text: source[start..i].to_owned(),
                line: start_line,
                column: start_column,
                start,
                end: i,
                literal: false,
            });
            continue;
        }
        if ch == '"' || ch == '\'' || (ch == 'r' && source[i..].starts_with("r#")) {
            let quote = if ch == '\'' { '\'' } else { '"' };
            i += width;
            column += 1;
            let mut escaped = false;
            while i < bytes.len() {
                let current = source[i..].chars().next().ok_or("invalid literal")?;
                i += current.len_utf8();
                column += 1;
                if current == '\n' {
                    line += 1;
                    column = 1;
                }
                if current == quote && !escaped {
                    break;
                }
                escaped = current == '\\' && !escaped;
                if current != '\\' {
                    escaped = false;
                }
            }
            tokens.push(Token {
                text: source[start..i].to_owned(),
                line: start_line,
                column: start_column,
                start,
                end: i,
                literal: true,
            });
            continue;
        }
        let two = if i + 2 <= bytes.len() {
            &source[i..i + 2]
        } else {
            ""
        };
        let text = if matches!(
            two,
            "::" | "->" | "=>" | "==" | "!=" | "<=" | ">=" | "&&" | "||"
        ) {
            i += 2;
            column += 2;
            two.to_owned()
        } else {
            i += width;
            column += 1;
            ch.to_string()
        };
        tokens.push(Token {
            text,
            line: start_line,
            column: start_column,
            start,
            end: i,
            literal: ch.is_ascii_digit(),
        });
    }
    Ok(tokens)
}

fn matching(tokens: &[Token], open: usize, left: &str, right: &str) -> Option<usize> {
    let mut depth = 0usize;
    for (index, token) in tokens.iter().enumerate().skip(open) {
        if token.text == left {
            depth += 1;
        } else if token.text == right {
            depth = depth.checked_sub(1)?;
            if depth == 0 {
                return Some(index);
            }
        }
    }
    None
}

fn path_join(context: &[String], name: &str) -> String {
    if context.is_empty() {
        name.to_owned()
    } else {
        format!("{}::{name}", context.join("::"))
    }
}

fn discover_functions(
    file: &str,
    tokens: &[Token],
    start: usize,
    end: usize,
    context: &mut Vec<String>,
    inside_verus: bool,
    output: &mut Vec<Function>,
) {
    let mut i = start;
    while i < end {
        if tokens[i].text == "mod" && i + 2 < end && tokens[i + 2].text == "{" {
            if let Some(close) = matching(tokens, i + 2, "{", "}") {
                context.push(tokens[i + 1].text.clone());
                discover_functions(file, tokens, i + 3, close, context, inside_verus, output);
                context.pop();
                i = close + 1;
                continue;
            }
        }
        if (tokens[i].text == "trait" || tokens[i].text == "impl") && i + 1 < end {
            if let Some(open) = (i + 1..end).find(|&position| tokens[position].text == "{") {
                if let Some(close) = matching(tokens, open, "{", "}") {
                    let label = if tokens[i].text == "trait" {
                        format!("trait {}", tokens[i + 1].text)
                    } else {
                        format!(
                            "impl {}",
                            tokens[i + 1..open]
                                .iter()
                                .map(|t| t.text.as_str())
                                .collect::<Vec<_>>()
                                .join(" ")
                        )
                    };
                    context.push(label);
                    discover_functions(
                        file,
                        tokens,
                        open + 1,
                        close,
                        context,
                        inside_verus,
                        output,
                    );
                    context.pop();
                    i = close + 1;
                    continue;
                }
            }
        }
        if tokens[i].text == "verus"
            && i + 2 < end
            && tokens[i + 1].text == "!"
            && tokens[i + 2].text == "{"
        {
            if let Some(close) = matching(tokens, i + 2, "{", "}") {
                discover_functions(file, tokens, i + 3, close, context, true, output);
                i = close + 1;
                continue;
            }
        }
        if tokens[i].text == "fn" && i + 1 < end {
            let name = tokens[i + 1].text.clone();
            let mode =
                if i > start && matches!(tokens[i - 1].text.as_str(), "spec" | "proof" | "exec") {
                    tokens[i - 1].text.clone()
                } else {
                    "exec".to_owned()
                };
            let declaration_start =
                if i > start && matches!(tokens[i - 1].text.as_str(), "spec" | "proof" | "exec") {
                    i - 1
                } else {
                    i
                };
            let mut cursor = i + 2;
            let mut signature_end = cursor;
            let mut body_start = None;
            let mut declaration_end = cursor;
            while cursor < end {
                if tokens[cursor].text == "{" {
                    body_start = Some(cursor);
                    declaration_end = matching(tokens, cursor, "{", "}").unwrap_or(cursor);
                    break;
                }
                if tokens[cursor].text == ";" {
                    declaration_end = cursor;
                    break;
                }
                if matches!(
                    tokens[cursor].text.as_str(),
                    "requires" | "ensures" | "decreases" | "recommends" | "opens_invariants"
                ) {
                    signature_end = cursor.saturating_sub(1);
                } else if signature_end == i + 2 {
                    signature_end = cursor;
                }
                cursor += 1;
            }
            output.push(Function {
                name: name.clone(),
                qualified_name: path_join(context, &name),
                mode,
                span: Span {
                    file: file.to_owned(),
                    first_line: tokens[declaration_start].line,
                    last_line: tokens[declaration_end].line,
                },
                start_token: declaration_start,
                signature_end,
                body_start,
                end_token: declaration_end,
                inside_verus,
                context: context.join("::"),
            });
            i = declaration_end + 1;
            continue;
        }
        i += 1;
    }
}

fn validate_verus(source: &str, tokens: &[Token]) -> Result<(), String> {
    verus_syn::parse_file(source).map_err(|error| error.to_string())?;
    let mut i = 0usize;
    while i + 2 < tokens.len() {
        if tokens[i].text == "verus" && tokens[i + 1].text == "!" && tokens[i + 2].text == "{" {
            let close = matching(tokens, i + 2, "{", "}").ok_or("unclosed verus! macro")?;
            let start_byte = tokens[i + 2].end;
            let end_byte = tokens[close].start;
            verus_syn::parse_file(&source[start_byte..end_byte])
                .map_err(|error| format!("inside verus! at line {}: {error}", tokens[i].line))?;
            i = close;
        }
        i += 1;
    }
    Ok(())
}

fn clause_end(tokens: &[Token], start: usize, limit: usize) -> usize {
    let mut cursor = start + 1;
    let mut depth = 0isize;
    while cursor <= limit {
        match tokens[cursor].text.as_str() {
            "(" | "[" => depth += 1,
            ")" | "]" => depth -= 1,
            "requires" | "ensures" | "decreases" | "recommends" | "opens_invariants"
                if depth == 0 =>
            {
                return cursor.saturating_sub(1)
            }
            "{" if depth == 0 => return cursor.saturating_sub(1),
            _ => {}
        }
        cursor += 1;
    }
    limit
}

fn canonical_token_stream(stream: TokenStream) -> Vec<String> {
    fn push_tree(tree: TokenTree, output: &mut Vec<String>) {
        match tree {
            TokenTree::Group(group) => {
                let delimiters = match group.delimiter() {
                    Delimiter::Parenthesis => Some(("(", ")")),
                    Delimiter::Brace => Some(("{", "}")),
                    Delimiter::Bracket => Some(("[", "]")),
                    Delimiter::None => None,
                };
                if let Some((open, _)) = delimiters {
                    output.push(open.to_owned());
                }
                for nested in group.stream() {
                    push_tree(nested, output);
                }
                if let Some((_, close)) = delimiters {
                    output.push(close.to_owned());
                }
            }
            TokenTree::Ident(ident) => output.push(ident.to_string()),
            TokenTree::Punct(punct) => output.push(punct.as_char().to_string()),
            TokenTree::Literal(literal) => output.push(literal.to_string()),
        }
    }

    let mut output = Vec::new();
    for tree in stream {
        push_tree(tree, &mut output);
    }
    output
}

fn ast_tokens(value: &impl ToTokens) -> Vec<String> {
    canonical_token_stream(value.to_token_stream())
}

fn proof_annotation(attribute: &Attribute) -> bool {
    let name = attribute
        .path()
        .segments
        .last()
        .map(|segment| segment.ident.to_string())
        .unwrap_or_default();
    matches!(
        name.as_str(),
        "auto_trigger"
            | "decreases_by"
            | "loop_isolation"
            | "opaque"
            | "rlimit"
            | "spinoff_prover"
            | "trigger"
    )
}

fn is_spec_signature(signature: &Signature) -> bool {
    matches!(signature.mode, FnMode::Spec(_) | FnMode::SpecChecked(_))
}

fn is_predicate(signature: &Signature) -> bool {
    match &signature.output {
        ReturnType::Type(_, _, _, ty) => ast_tokens(ty.as_ref()) == ["bool"],
        ReturnType::Default => false,
    }
}

fn has_type_invariant(attributes: &[Attribute]) -> bool {
    attributes.iter().any(|attribute| {
        attribute
            .path()
            .segments
            .last()
            .is_some_and(|segment| segment.ident == "type_invariant")
    })
}

fn function_span(file: &str, qualified_name: &str, functions: &[Function]) -> Span {
    let name = qualified_name.rsplit("::").next().unwrap_or(qualified_name);
    functions
        .iter()
        .find(|function| function.qualified_name == qualified_name)
        .or_else(|| {
            let mut matches = functions.iter().filter(|function| function.name == name);
            let first = matches.next()?;
            matches.next().is_none().then_some(first)
        })
        .map(|function| function.span.clone())
        .unwrap_or(Span {
            file: file.to_owned(),
            first_line: 1,
            last_line: 1,
        })
}

fn push_ast_function(
    file: &str,
    qualified_name: String,
    signature: &Signature,
    attributes: &[Attribute],
    complete_stream: TokenStream,
    functions: &[Function],
    output: &mut Vec<Element>,
) {
    let span = function_span(file, &qualified_name, functions);
    let complete_tokens = canonical_token_stream(complete_stream);
    let kind = if is_spec_signature(signature) {
        if is_predicate(signature) {
            "predicate"
        } else {
            "spec_function"
        }
    } else {
        "signature"
    };
    let primary_tokens = if is_spec_signature(signature) {
        complete_tokens.clone()
    } else {
        ast_tokens(signature)
    };
    output.push(Element {
        qualified_name: qualified_name.clone(),
        kind: kind.to_owned(),
        tokens: primary_tokens,
        span: span.clone(),
        semantics_complete: true,
    });

    let contracts: [(&str, Option<TokenStream>); 3] = [
        (
            "requires",
            signature
                .spec
                .requires
                .as_ref()
                .map(ToTokens::to_token_stream),
        ),
        (
            "ensures",
            signature
                .spec
                .ensures
                .as_ref()
                .map(ToTokens::to_token_stream),
        ),
        (
            "decreases",
            signature
                .spec
                .decreases
                .as_ref()
                .map(ToTokens::to_token_stream),
        ),
    ];
    for (name, stream) in contracts {
        if let Some(stream) = stream {
            output.push(Element {
                qualified_name: format!("{qualified_name}::{name}#1"),
                kind: "contract".to_owned(),
                tokens: canonical_token_stream(stream),
                span: span.clone(),
                semantics_complete: true,
            });
        }
    }
    if has_type_invariant(attributes) {
        output.push(Element {
            qualified_name: format!("{qualified_name}::type_invariant"),
            kind: "type_invariant".to_owned(),
            tokens: complete_tokens,
            span,
            semantics_complete: true,
        });
    }
}

fn walk_ast_items(
    file: &str,
    items: &[Item],
    context: &mut Vec<String>,
    functions: &[Function],
    output: &mut Vec<Element>,
) -> Result<(), String> {
    for item in items {
        match item {
            Item::Fn(function) => {
                let mut filtered = function.clone();
                filtered
                    .attrs
                    .retain(|attribute| !proof_annotation(attribute));
                let qualified = path_join(context, &function.sig.ident.to_string());
                push_ast_function(
                    file,
                    qualified,
                    &function.sig,
                    &function.attrs,
                    filtered.to_token_stream(),
                    functions,
                    output,
                );
            }
            Item::Mod(module) => {
                if let Some((_, nested)) = &module.content {
                    context.push(module.ident.to_string());
                    walk_ast_items(file, nested, context, functions, output)?;
                    context.pop();
                }
            }
            Item::Impl(implementation) => {
                let self_type = ast_tokens(implementation.self_ty.as_ref()).join(" ");
                context.push(format!("impl {self_type}"));
                for member in &implementation.items {
                    if let ImplItem::Fn(function) = member {
                        let mut filtered = function.clone();
                        filtered
                            .attrs
                            .retain(|attribute| !proof_annotation(attribute));
                        let qualified = path_join(context, &function.sig.ident.to_string());
                        push_ast_function(
                            file,
                            qualified,
                            &function.sig,
                            &function.attrs,
                            filtered.to_token_stream(),
                            functions,
                            output,
                        );
                    }
                }
                context.pop();
            }
            Item::Trait(item_trait) => {
                context.push(format!("trait {}", item_trait.ident));
                for member in &item_trait.items {
                    if let TraitItem::Fn(function) = member {
                        let mut filtered = function.clone();
                        filtered
                            .attrs
                            .retain(|attribute| !proof_annotation(attribute));
                        let qualified = path_join(context, &function.sig.ident.to_string());
                        push_ast_function(
                            file,
                            qualified,
                            &function.sig,
                            &function.attrs,
                            filtered.to_token_stream(),
                            functions,
                            output,
                        );
                    }
                }
                context.pop();
            }
            Item::Macro(item_macro)
                if item_macro
                    .mac
                    .path
                    .segments
                    .last()
                    .is_some_and(|segment| segment.ident == "verus") =>
            {
                let parsed = verus_syn::parse2::<verus_syn::File>(item_macro.mac.tokens.clone())
                    .map_err(|error| format!("inside verus! macro: {error}"))?;
                walk_ast_items(file, &parsed.items, context, functions, output)?;
            }
            _ => {}
        }
    }
    Ok(())
}

fn elements(
    source: &str,
    file: &str,
    functions: &[Function],
) -> Result<Vec<Element>, ExtractionFailure> {
    let parsed = verus_syn::parse_file(source).map_err(|error| ExtractionFailure {
        kind: "parse_error".to_owned(),
        element: None,
        message: error.to_string(),
    })?;
    let mut output = Vec::new();
    walk_ast_items(file, &parsed.items, &mut Vec::new(), functions, &mut output).map_err(
        |message| ExtractionFailure {
            kind: "parse_error".to_owned(),
            element: None,
            message,
        },
    )?;
    if let Some(element) = output.iter().find(|element| {
        matches!(
            element.kind.as_str(),
            "spec_function" | "predicate" | "type_invariant"
        ) && !(element.tokens.iter().any(|token| token == "{")
            && element.tokens.iter().any(|token| token == "}"))
    }) {
        return Err(ExtractionFailure {
            kind: "incomplete_semantics".to_owned(),
            element: Some(element.qualified_name.clone()),
            message: "semantics-defining element has no complete body or expression".to_owned(),
        });
    }
    output.sort_by(|left, right| {
        (left.qualified_name.as_str(), left.kind.as_str())
            .cmp(&(right.qualified_name.as_str(), right.kind.as_str()))
    });
    Ok(output)
}

fn units(file: &str, functions: &[Function]) -> Vec<Unit> {
    let compilation_unit = Path::new(file)
        .file_stem()
        .and_then(|name| name.to_str())
        .unwrap_or(file);
    functions
        .iter()
        .filter(|function| {
            function.body_start.is_some() && function.mode != "spec" && function.mode != "proof"
        })
        .map(|function| Unit {
            qualified_name: function.qualified_name.clone(),
            kind: "function_body".to_owned(),
            span: function.span.clone(),
            compilation_unit: compilation_unit.to_owned(),
            inside_verus: Some(function.inside_verus),
        })
        .collect()
}

fn calls(file: &str, tokens: &[Token], functions: &[Function]) -> (Vec<String>, Vec<Edge>) {
    let by_name: BTreeMap<&str, Vec<&Function>> =
        functions.iter().fold(BTreeMap::new(), |mut map, function| {
            map.entry(function.name.as_str())
                .or_default()
                .push(function);
            map
        });
    let nodes: BTreeSet<String> = functions
        .iter()
        .map(|function| function.qualified_name.clone())
        .collect();
    let mut edges = BTreeSet::new();
    for caller in functions
        .iter()
        .filter(|function| function.span.file == file)
    {
        let mut cursor = caller.signature_end.saturating_add(1);
        while cursor < caller.end_token {
            if tokens[cursor + 1].text == "(" {
                if let Some(candidates) = by_name.get(tokens[cursor].text.as_str()) {
                    if candidates.len() == 1
                        && candidates[0].qualified_name != caller.qualified_name
                    {
                        let proof = caller.mode == "proof"
                            || tokens[caller.start_token..=cursor]
                                .iter()
                                .rev()
                                .take(8)
                                .any(|token| token.text == "by");
                        edges.insert(Edge {
                            caller: caller.qualified_name.clone(),
                            callee: candidates[0].qualified_name.clone(),
                            kind: if proof { "lemma_use" } else { "call" }.to_owned(),
                        });
                    }
                }
            }
            cursor += 1;
        }
    }
    (nodes.into_iter().collect(), edges.into_iter().collect())
}

fn token_records(file: &str, tokens: &[Token], functions: &[Function]) -> Vec<TokenRecord> {
    tokens
        .iter()
        .map(|token| {
            let owner = functions
                .iter()
                .filter(|function| {
                    function.span.first_line <= token.line && token.line <= function.span.last_line
                })
                .min_by_key(|function| function.span.last_line - function.span.first_line);
            TokenRecord {
                text: token.text.clone(),
                kind: if token.literal {
                    "literal"
                } else if is_ident_start(token.text.chars().next().unwrap_or('_')) {
                    "identifier"
                } else {
                    "punctuation"
                }
                .to_owned(),
                file: file.to_owned(),
                line: token.line,
                column: token.column,
                enclosing_unit: owner
                    .map(|function| function.qualified_name.clone())
                    .unwrap_or_default(),
                literal: token.literal,
            }
        })
        .collect()
}

fn constructs(tokens: &[Token], functions: &[Function]) -> Vec<Construct> {
    let mut output = Vec::new();
    for function in functions {
        let mut markers = Vec::new();
        let prefix = &tokens[function.start_token.saturating_sub(16)..function.start_token];
        let prefix_text = prefix
            .iter()
            .map(|token| token.text.as_str())
            .collect::<Vec<_>>()
            .join(" ");
        if prefix_text.contains("verifier :: external_body") {
            markers.push("verifier external_body".to_owned());
        }
        if prefix_text.contains("verifier :: external") {
            markers.push("verifier external".to_owned());
        }
        output.push(Construct {
            kind: if !markers.is_empty() {
                "trusted_escape_hatch"
            } else if function.mode == "proof" {
                "proof_annotation"
            } else if function.mode == "spec" {
                "specification"
            } else {
                "executable"
            }
            .to_owned(),
            span: function.span.clone(),
            enclosing_unit: function.qualified_name.clone(),
            markers,
        });
        let limit = function.body_start.unwrap_or(function.end_token);
        for cursor in function.signature_end.saturating_add(1)..limit {
            if matches!(tokens[cursor].text.as_str(), "requires" | "ensures") {
                let end = clause_end(tokens, cursor, limit);
                output.push(Construct {
                    kind: "specification".to_owned(),
                    span: Span {
                        file: function.span.file.clone(),
                        first_line: tokens[cursor].line,
                        last_line: tokens[end].line,
                    },
                    enclosing_unit: function.qualified_name.clone(),
                    markers: Vec::new(),
                });
            }
        }
    }
    output
}

fn bindings(file: &str, tokens: &[Token], functions: &[Function]) -> Vec<Binding> {
    let by_name: BTreeMap<&str, Vec<&Function>> =
        functions.iter().fold(BTreeMap::new(), |mut map, function| {
            map.entry(function.name.as_str())
                .or_default()
                .push(function);
            map
        });
    let mut output: Vec<Binding> = functions
        .iter()
        .filter(|function| function.span.file == file)
        .map(|function| Binding {
            binding_id: function.qualified_name.clone(),
            name: function.name.clone(),
            role: "declaration".to_owned(),
            span: Span {
                file: function.span.file.clone(),
                first_line: tokens[function.start_token].line,
                last_line: tokens[function.start_token].line,
            },
            qualified_name: function.qualified_name.clone(),
        })
        .collect();
    for function in functions
        .iter()
        .filter(|function| function.span.file == file)
    {
        for cursor in function.signature_end.saturating_add(1)..function.end_token {
            if cursor + 1 < tokens.len() && tokens[cursor + 1].text == "(" {
                if let Some(candidates) = by_name.get(tokens[cursor].text.as_str()) {
                    if candidates.len() == 1 {
                        output.push(Binding {
                            binding_id: candidates[0].qualified_name.clone(),
                            name: tokens[cursor].text.clone(),
                            role: "reference".to_owned(),
                            span: Span {
                                file: function.span.file.clone(),
                                first_line: tokens[cursor].line,
                                last_line: tokens[cursor].line,
                            },
                            qualified_name: candidates[0].qualified_name.clone(),
                        });
                    }
                }
            }
        }
    }
    output
}

fn regions(file: &str, tokens: &[Token], functions: &[Function], edges: &[Edge]) -> Vec<Region> {
    let mut grouped: BTreeMap<&str, Vec<&Function>> = BTreeMap::new();
    for function in functions {
        grouped
            .entry(function.context.as_str())
            .or_default()
            .push(function);
    }
    grouped
        .into_iter()
        .map(|(context, members)| {
            let first = members
                .iter()
                .map(|function| function.span.first_line)
                .min()
                .unwrap_or(1);
            let last = members
                .iter()
                .map(|function| function.span.last_line)
                .max()
                .unwrap_or(first);
            let declarations: Vec<String> = members
                .iter()
                .map(|function| function.qualified_name.clone())
                .collect();
            let declaration_set: BTreeSet<&str> = declarations.iter().map(String::as_str).collect();
            let dependencies = edges
                .iter()
                .filter(|edge| {
                    declaration_set.contains(edge.caller.as_str())
                        && declaration_set.contains(edge.callee.as_str())
                })
                .map(|edge| Dependency {
                    declaration: edge.caller.clone(),
                    depends_on: edge.callee.clone(),
                })
                .collect();
            let fixed_positions = tokens
                .iter()
                .filter(|token| token.text == "macro_rules")
                .map(|token| format!("{file}:{}", token.line))
                .collect();
            Region {
                region_id: if context.is_empty() {
                    format!("{file}::<root>")
                } else {
                    format!("{file}::{context}")
                },
                span: Span {
                    file: file.to_owned(),
                    first_line: first,
                    last_line: last,
                },
                declarations,
                dependencies,
                fixed_positions,
            }
        })
        .collect()
}

fn parse_args() -> Result<(String, Vec<String>), String> {
    let mut arguments = env::args().skip(1);
    let mut mode = None;
    let mut files = Vec::new();
    while let Some(argument) = arguments.next() {
        if argument == "--mode" {
            mode = arguments.next();
        } else if argument == "--include-frame-conditions" {
            // Accepted for command symmetry; Verus has no SPARK frame opt-in.
        } else if argument.starts_with('-') {
            return Err(format!("unknown option {argument}"));
        } else {
            files.push(argument);
        }
    }
    let mode = mode.ok_or("--mode is required")?;
    if !MODES.contains(&mode.as_str()) {
        return Err(format!("unknown mode {mode}"));
    }
    if files.is_empty() {
        return Err("at least one source file is required".to_owned());
    }
    Ok((mode, files))
}

fn main() {
    if env::args().nth(1).as_deref() == Some("--version") {
        println!(
            "verus-syn-helper {} (verus_syn 0.0.0-2026-12-06-0432)",
            env!("CARGO_PKG_VERSION")
        );
        return;
    }
    let (mode, files) = match parse_args() {
        Ok(value) => value,
        Err(message) => {
            eprintln!("{message}");
            std::process::exit(2);
        }
    };
    let mut all_tokens = Vec::new();
    let mut all_functions = Vec::new();
    let mut all_elements = Vec::new();
    let mut errors = Vec::new();
    for file in &files {
        let source = match fs::read_to_string(file) {
            Ok(source) => source,
            Err(error) => {
                errors.push(ErrorRecord {
                    kind: "io_error".to_owned(),
                    file: file.clone(),
                    message: error.to_string(),
                    element: None,
                });
                continue;
            }
        };
        let tokens = match lex(&source) {
            Ok(tokens) => tokens,
            Err(message) => {
                errors.push(ErrorRecord {
                    kind: "parse_error".to_owned(),
                    file: file.clone(),
                    message,
                    element: None,
                });
                continue;
            }
        };
        if let Err(message) = validate_verus(&source, &tokens) {
            errors.push(ErrorRecord {
                kind: "parse_error".to_owned(),
                file: file.clone(),
                message,
                element: None,
            });
            continue;
        }
        let mut functions = Vec::new();
        discover_functions(
            file,
            &tokens,
            0,
            tokens.len(),
            &mut Vec::new(),
            false,
            &mut functions,
        );
        if mode == "elements" {
            match elements(&source, file, &functions) {
                Ok(values) => all_elements.extend(values),
                Err(failure) => {
                    errors.push(ErrorRecord {
                        kind: failure.kind,
                        file: file.clone(),
                        message: failure.message,
                        element: failure.element,
                    });
                    continue;
                }
            }
        }
        all_tokens.push((file.clone(), tokens));
        all_functions.extend(functions);
    }
    let mut output = serde_json::json!({
        "parser": "verus_syn",
        "parser_version": "0.0.0-2026-12-06-0432",
        "mode": mode,
        "files": files,
        "errors": errors,
    });
    let object = output.as_object_mut().expect("JSON object");
    if !object["errors"]
        .as_array()
        .expect("errors array")
        .is_empty()
    {
        match mode.as_str() {
            "callgraph" => {
                object.insert("nodes".into(), serde_json::json!([]));
                object.insert("edges".into(), serde_json::json!([]));
                object.insert("packages".into(), serde_json::json!([]));
            }
            value => {
                object.insert(value.to_owned(), serde_json::json!([]));
            }
        }
    } else {
        match mode.as_str() {
            "elements" => {
                object.insert(
                    "elements".into(),
                    serde_json::to_value(all_elements).expect("serialize elements"),
                );
            }
            "units" => {
                let values: Vec<Unit> = all_tokens
                    .iter()
                    .flat_map(|(file, _)| {
                        units(
                            file,
                            &all_functions
                                .iter()
                                .filter(|function| function.span.file == *file)
                                .cloned()
                                .collect::<Vec<_>>(),
                        )
                    })
                    .collect();
                object.insert(
                    "units".into(),
                    serde_json::to_value(values).expect("serialize units"),
                );
            }
            "callgraph" => {
                let mut nodes = BTreeSet::new();
                let mut edges = BTreeSet::new();
                for (file, tokens) in &all_tokens {
                    let (n, e) = calls(file, tokens, &all_functions);
                    nodes.extend(n);
                    edges.extend(e);
                }
                object.insert(
                    "nodes".into(),
                    serde_json::to_value(nodes).expect("serialize nodes"),
                );
                object.insert(
                    "edges".into(),
                    serde_json::to_value(edges).expect("serialize edges"),
                );
                object.insert(
                    "packages".into(),
                    serde_json::to_value(Vec::<PackageRecord>::new()).expect("serialize packages"),
                );
            }
            "tokens" => {
                let values: Vec<TokenRecord> = all_tokens
                    .iter()
                    .flat_map(|(file, tokens)| {
                        let file_functions: Vec<Function> = all_functions
                            .iter()
                            .filter(|function| function.span.file == *file)
                            .cloned()
                            .collect();
                        token_records(file, tokens, &file_functions)
                    })
                    .collect();
                object.insert(
                    "tokens".into(),
                    serde_json::to_value(values).expect("serialize tokens"),
                );
            }
            "constructs" => {
                let values: Vec<Construct> = all_tokens
                    .iter()
                    .flat_map(|(file, tokens)| {
                        let file_functions: Vec<Function> = all_functions
                            .iter()
                            .filter(|function| function.span.file == *file)
                            .cloned()
                            .collect();
                        constructs(tokens, &file_functions)
                    })
                    .collect();
                object.insert(
                    "constructs".into(),
                    serde_json::to_value(values).expect("serialize constructs"),
                );
            }
            "bindings" => {
                let values: Vec<Binding> = all_tokens
                    .iter()
                    .flat_map(|(file, tokens)| bindings(file, tokens, &all_functions))
                    .collect();
                object.insert(
                    "bindings".into(),
                    serde_json::to_value(values).expect("serialize bindings"),
                );
            }
            "regions" => {
                let mut values = Vec::new();
                for (file, tokens) in &all_tokens {
                    let file_functions: Vec<Function> = all_functions
                        .iter()
                        .filter(|function| function.span.file == *file)
                        .cloned()
                        .collect();
                    let (_, edges) = calls(file, tokens, &all_functions);
                    values.extend(regions(file, tokens, &file_functions, &edges));
                }
                object.insert(
                    "regions".into(),
                    serde_json::to_value(values).expect("serialize regions"),
                );
            }
            _ => unreachable!(),
        }
    }
    println!(
        "{}",
        serde_json::to_string(&output).expect("serialize output")
    );
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn lexer_drops_comments_and_keeps_literals() {
        let tokens = lex("fn f() { // hidden\n let s = \"MiXeD\"; }").unwrap();
        assert!(!tokens.iter().any(|token| token.text == "hidden"));
        assert!(tokens
            .iter()
            .any(|token| token.text == "\"MiXeD\"" && token.literal));
    }

    #[test]
    fn lists_exec_function_outside_verus() {
        let source = "fn outside() {} verus! { exec fn inside() {} }";
        let tokens = lex(source).unwrap();
        let mut functions = Vec::new();
        discover_functions(
            "x.rs",
            &tokens,
            0,
            tokens.len(),
            &mut Vec::new(),
            false,
            &mut functions,
        );
        let listed = units("x.rs", &functions);
        assert_eq!(listed.len(), 2);
        assert!(!listed
            .iter()
            .find(|unit| unit.qualified_name == "outside")
            .unwrap()
            .inside_verus
            .unwrap());
        assert!(listed
            .iter()
            .find(|unit| unit.qualified_name == "inside")
            .unwrap()
            .inside_verus
            .unwrap());
    }

    #[test]
    fn spec_function_ast_stream_contains_body_and_contracts() {
        let source = "verus! { pub open spec fn limit<T>(x: int) -> int requires x > 0, ensures |r: int| r >= x, decreases x { x + 1 } }";
        let tokens = lex(source).unwrap();
        validate_verus(source, &tokens).unwrap();
        let mut functions = Vec::new();
        discover_functions(
            "x.rs",
            &tokens,
            0,
            tokens.len(),
            &mut Vec::new(),
            false,
            &mut functions,
        );
        let extracted = elements(source, "x.rs", &functions).unwrap();
        let function = extracted
            .iter()
            .find(|element| element.kind == "spec_function")
            .unwrap();
        for required in [
            "pub",
            "open",
            "spec",
            "limit",
            "T",
            "x",
            "int",
            "requires",
            "ensures",
            "decreases",
            "1",
            "{",
            "}",
        ] {
            assert!(function.tokens.iter().any(|token| token == required));
        }
        assert!(extracted.iter().any(|element| {
            element.kind == "contract" && element.qualified_name.ends_with("requires#1")
        }));
        assert!(extracted.iter().any(|element| {
            element.kind == "contract" && element.qualified_name.ends_with("ensures#1")
        }));
        assert!(extracted.iter().any(|element| {
            element.kind == "contract" && element.qualified_name.ends_with("decreases#1")
        }));
    }

    #[test]
    fn spec_function_body_changes_ast_stream() {
        fn stream(source: &str) -> Vec<String> {
            let tokens = lex(source).unwrap();
            let mut functions = Vec::new();
            discover_functions(
                "x.rs",
                &tokens,
                0,
                tokens.len(),
                &mut Vec::new(),
                false,
                &mut functions,
            );
            elements(source, "x.rs", &functions)
                .unwrap()
                .into_iter()
                .find(|element| element.kind == "spec_function")
                .unwrap()
                .tokens
        }
        assert_ne!(
            stream("verus! { spec fn limit() -> int { 1 } }"),
            stream("verus! { spec fn limit() -> int { 2 } }")
        );
    }
}

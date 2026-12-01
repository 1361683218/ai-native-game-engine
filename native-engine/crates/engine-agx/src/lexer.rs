//! AGX 词法分析器 —— 把源码切成带行号的 token。
//! 不引入依赖：手写扫描器，支持 GDScript 风格的注释/缩进/字面量/属性访问。

#[derive(Clone, Debug, PartialEq)]
pub enum Tok {
    Ident(String),
    Num(f64),
    Str(String),
    Colon,        // :
    Equal,        // =
    LParen, RParen, LBracket, RBracket, LBrace, RBrace, Comma,
    Dot,          // .  属性访问
    DotDot,       // :: Python 互操作 call "x.py"::func
    Plus, Minus, Star, Slash, Percent,
    PlusEq, MinusEq, StarEq, SlashEq, PercentEq,  // v0.6 复合赋值 += -= *= /= %=
    StarStar,                                      // v0.9 幂运算 ** (右结合)
    Amp, Pipe, Caret, Shl, Shr, Tilde,             // v0.9 位运算 & | ^ << >> ~
    AmpEq, PipeEq, CaretEq, ShlEq, ShrEq,          // v0.9 复合位赋值 &= |= ^= <<= >>=
    Greater, Less, GreaterEq, LessEq, EqEq, NotEq, And, Or, Not,
    Indent, Dedent, Newline, Eof,
}

#[derive(Clone, Debug)]
pub struct Token {
    pub tok: Tok,
    pub line: usize,
}

#[derive(Clone, Debug)]
pub struct LexError {
    pub line: usize,
    pub msg: String,
}

/// 词法分析：输入源码，输出 token 流。
/// 缩进用空格计数（4 空格一级，和 GDScript 一致），tab 按 4 算。
pub fn lex(src: &str) -> Result<Vec<Token>, LexError> {
    let mut out = Vec::new();
    let mut indents = vec![0usize];
    for (li, raw) in src.lines().enumerate() {
        let line = li + 1;
        let expanded = raw.replace('\t', "    ");
        let trimmed = expanded.trim();
        if trimmed.is_empty() || trimmed.starts_with('#') {
            continue;
        }
        let lead = expanded.len() - expanded.trim_start().len();
        let top = *indents.last().unwrap();
        if lead > top {
            indents.push(lead);
            out.push(Token { tok: Tok::Indent, line });
        } else if lead < top {
            while indents.len() > 1 && lead < *indents.last().unwrap() {
                indents.pop();
                out.push(Token { tok: Tok::Dedent, line });
            }
            if lead != *indents.last().unwrap() {
                return Err(LexError { line, msg: format!("缩进不对齐：{} 空格", lead) });
            }
        }

        let chars: Vec<char> = trimmed.chars().collect();
        let mut i = 0;
        while i < chars.len() {
            let c = chars[i];
            if c == '#' { break; }
            if c.is_whitespace() { i += 1; continue; }

            if c == '"' || c == '\'' {
                let quote = c;
                i += 1;
                let mut s = String::new();
                let mut closed = false;
                while i < chars.len() {
                    if chars[i] == '\\' && i + 1 < chars.len() {
                        let n = chars[i + 1];
                        s.push(match n { 'n' => '\n', 't' => '\t', other => other });
                        i += 2;
                        continue;
                    }
                    if chars[i] == quote { closed = true; i += 1; break; }
                    s.push(chars[i]);
                    i += 1;
                }
                if !closed { return Err(LexError { line, msg: "字符串没闭合".into() }); }
                out.push(Token { tok: Tok::Str(s), line });
                continue;
            }

            if c.is_ascii_digit() || (c == '-' && i + 1 < chars.len() && chars[i+1].is_ascii_digit())
               || (c == '.' && i + 1 < chars.len() && chars[i+1].is_ascii_digit()) {
                let start = i;
                if chars[i] == '-' { i += 1; }
                while i < chars.len() && (chars[i].is_ascii_digit() || chars[i] == '.') { i += 1; }
                let s: String = chars[start..i].iter().collect();
                match s.parse::<f64>() {
                    Ok(n) => out.push(Token { tok: Tok::Num(n), line }),
                    Err(_) => return Err(LexError { line, msg: format!("非法数字 '{}'", s) }),
                }
                continue;
            }

            if c.is_alphabetic() || c == '_' {
                let start = i;
                while i < chars.len() {
                    let ch = chars[i];
                    if ch.is_alphanumeric() || ch == '_' { i += 1; continue; }
                    // 连字符允许出现在标识符内部（eiffel-tower / night-hero），
                    // 但末尾的 - 不吞（避免把 "a - b" 的减号吃掉）
                    if ch == '-' && i + 1 < chars.len() && (chars[i+1].is_alphanumeric() || chars[i+1] == '_') {
                        i += 1; continue;
                    }
                    break;
                }
                let s: String = chars[start..i].iter().collect();
                out.push(Token { tok: Tok::Ident(s), line });
                continue;
            }

            let t = match c {
                ':' => {
                    if i + 1 < chars.len() && chars[i+1] == ':' { i += 1; Tok::DotDot }
                    else { Tok::Colon }
                }
                '=' => {
                    if i + 1 < chars.len() && chars[i+1] == '=' { i += 1; Tok::EqEq }
                    else { Tok::Equal }
                }
                '!' => {
                    if i + 1 < chars.len() && chars[i+1] == '=' { i += 1; Tok::NotEq }
                    else { return Err(LexError { line, msg: "单独的 ! 不支持，用 !=".into() }); }
                }
                '>' => {
                    if i + 1 < chars.len() && chars[i+1] == '=' { i += 1; Tok::GreaterEq }
                    else if i + 1 < chars.len() && chars[i+1] == '>' {
                        if i + 2 < chars.len() && chars[i+2] == '=' { i += 2; Tok::ShrEq }
                        else { i += 1; Tok::Shr }
                    }
                    else { Tok::Greater }
                }
                '<' => {
                    if i + 1 < chars.len() && chars[i+1] == '=' { i += 1; Tok::LessEq }
                    else if i + 1 < chars.len() && chars[i+1] == '<' {
                        if i + 2 < chars.len() && chars[i+2] == '=' { i += 2; Tok::ShlEq }
                        else { i += 1; Tok::Shl }
                    }
                    else { Tok::Less }
                }
                '(' => Tok::LParen,
                ')' => Tok::RParen,
                '[' => Tok::LBracket,
                ']' => Tok::RBracket,
                '{' => Tok::LBrace,
                '}' => Tok::RBrace,
                ',' => Tok::Comma,
                '+' => {
                    if i + 1 < chars.len() && chars[i+1] == '=' { i += 1; Tok::PlusEq }
                    else { Tok::Plus }
                }
                '-' => {
                    if i + 1 < chars.len() && chars[i+1] == '=' { i += 1; Tok::MinusEq }
                    else { Tok::Minus }
                }
                '*' => {
                    if i + 1 < chars.len() && chars[i+1] == '*' { i += 1; Tok::StarStar }
                    else if i + 1 < chars.len() && chars[i+1] == '=' { i += 1; Tok::StarEq }
                    else { Tok::Star }
                }
                '/' => {
                    if i + 1 < chars.len() && chars[i+1] == '=' { i += 1; Tok::SlashEq }
                    else { Tok::Slash }
                }
                '%' => {
                    if i + 1 < chars.len() && chars[i+1] == '=' { i += 1; Tok::PercentEq }
                    else { Tok::Percent }
                }
                '&' => {
                    if i + 1 < chars.len() && chars[i+1] == '=' { i += 1; Tok::AmpEq }
                    else { Tok::Amp }
                }
                '|' => {
                    if i + 1 < chars.len() && chars[i+1] == '=' { i += 1; Tok::PipeEq }
                    else { Tok::Pipe }
                }
                '^' => {
                    if i + 1 < chars.len() && chars[i+1] == '=' { i += 1; Tok::CaretEq }
                    else { Tok::Caret }
                }
                '~' => Tok::Tilde,
                '.' => Tok::Dot,
                other => return Err(LexError { line, msg: format!("不认识的字符 '{}'", other) }),
            };
            out.push(Token { tok: t, line });
            i += 1;
        }
        out.push(Token { tok: Tok::Newline, line });
    }
    let eof_line = src.lines().count().max(1);
    while indents.len() > 1 {
        indents.pop();
        out.push(Token { tok: Tok::Dedent, line: eof_line });
    }
    out.push(Token { tok: Tok::Eof, line: eof_line });
    Ok(out)
}

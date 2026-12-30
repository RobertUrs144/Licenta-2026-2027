// PreToolUse hook: protects secrets and raw data, and limits where agents write.
//
// Usage: node protect-paths.mjs [role]   (tool call as JSON on stdin)
// The role comes from the argument (agent frontmatter) or from agent_type
// (settings.json safety net). Any other caller gets the common rules only.
// Exit 0 = no objection, exit 2 = blocked, reason on stderr.
//
// LIMIT: shell commands are checked by pattern. A script that is run from the
// shell can still write anywhere, and so can unusual shell syntax. This guards
// against mistakes; it is not a sandbox.

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = fs.realpathSync(path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..'));
const RAW = 'results/raw';

const READ_ONLY = new Set(['architect', 'adr-lookup', 'code-searcher', 'code-reviewer',
  'constraints-reviewer', 'literature-verifier', 'thesis-reviewer']);
const SCOPED = {
  'eval-analyst': {
    allows: (p) => p.startsWith('eval/') || p.startsWith('results/derived/'),
    text: 'eval/ and results/derived/',
  },
  'qa-tester': {
    allows: (p) => !p.startsWith('results/') && (/(^|\/)(tests|__tests__)\//.test(p)
      || /(^|\/)(test_[^/]*\.py|[^/]*_test\.py|conftest\.py|[^/]*\.(test|spec)\.[cm]?[jt]sx?)$/.test(p)),
    text: 'test files (tests/, __tests__/, test_*.py, *.test.ts, ...)',
  },
};

const SECRET_NAMES = [
  /^\.env/i, /\.(pem|key|p12|pfx|jks|keystore)$/i, /^id_(rsa|ed25519|ecdsa|dsa)$/i,
  /service[-_]?account.*\.json$/i, /firebase-adminsdk.*\.json$/i,
  /^google-services\.json$/i, /^GoogleService-Info\.plist$/i,
  /^(credentials|secrets?)[^/]*\.(json|ya?ml|toml)$/i,
];
const SECRET_CONTENT = [
  /-----BEGIN [A-Z ]*PRIVATE KEY-----/, /\bAIza[0-9A-Za-z_-]{35}/,
  /\bgh[pousr]_[0-9A-Za-z]{36}/, /\bgithub_pat_[0-9A-Za-z_]{40}/,
];

class Blocked extends Error {}
const block = (reason) => { throw new Blocked(reason); };

// ---------- paths ----------

// Absolute path with symlinks resolved, also when the file does not exist yet.
function real(target, cwd) {
  let head = path.resolve(cwd, target.replace(/^~(?=\/|$)/, process.env.HOME ?? '~'));
  let tail = '';
  for (;;) {
    try { return path.join(fs.realpathSync(head), tail); } catch { /* not there: go up */ }
    const up = path.dirname(head);
    if (up === head) return path.join(head, tail);
    tail = path.join(path.basename(head), tail);
    head = up;
  }
}
const relative = (abs) => path.relative(ROOT, abs).split(path.sep).join('/');
const fold = (p) => (process.platform === 'linux' ? p : p.toLowerCase());
const inRaw = (rel) => fold(rel).startsWith(`${RAW}/`);
const isDir = (abs) => { try { return fs.statSync(abs).isDirectory(); } catch { return false; } };

// True if rel (may contain globs) is results/raw, is inside it, or contains it.
function coversRaw(rel) {
  if (rel === '') return true;
  if (/^\.\.(\/\.\.)*$/.test(rel)) return true;
  const raw = RAW.split('/');
  return fold(rel).split('/').slice(0, raw.length).every((seg, i) => {
    const rx = seg.replace(/[.+^${}()|\\]/g, '\\$&').replace(/\*/g, '.*').replace(/\?/g, '.');
    try { return new RegExp(`^${rx}$`).test(raw[i]); } catch { return true; }
  });
}

// kind: 'create' = may make a new file, 'change' = edits, moves or deletes.
function checkWrite(target, kind, role, cwd) {
  if (/^\/dev\/(null|stdout|stderr|tty|fd\/\d+)$/.test(target)) return;
  const scope = SCOPED[role];
  if (READ_ONLY.has(role)) block(`${role} is read-only and may not write ${target}.`);
  if (/[$`]/.test(target)) {
    if (scope) block(`${role} must use literal paths, not ${target}.`);
    if (target.includes(RAW) && kind === 'change') block(`${RAW}/ is append-only: ${target}`);
    return;
  }
  const abs = real(target, cwd);
  const rel = relative(abs);
  for (const name of [path.basename(target), path.basename(abs)]) {
    if (SECRET_NAMES.some((rx) => rx.test(name))) block(`${target} looks like a secrets file.`);
  }
  if (kind === 'change' && coversRaw(rel)) block(`${RAW}/ is append-only: ${target} may not be edited, moved or deleted.`);
  if (kind === 'create' && inRaw(rel) && (fs.existsSync(abs) || /[*?[]/.test(rel))) {
    block(`${RAW}/ is append-only: ${target} already exists. Use a new run file.`);
  }
  if (scope && !scope.allows(rel)) block(`${role} may write only in ${scope.text}, not ${target}.`);
}

function checkContent(text) {
  if (SECRET_CONTENT.some((rx) => rx.test(text))) block('the text contains what looks like a private key or access token.');
}

// ---------- shell ----------

// Separates heredoc bodies so that their text is not read as commands.
function splitHeredocs(src) {
  const out = [];
  const bodies = [];
  const ends = [];
  for (const line of src.split('\n')) {
    if (ends.length) {
      if (line.replace(ends[0].tabs ? /^\t+/ : /^/, '') === ends[0].word) ends.shift();
      else bodies.push(line);
      continue;
    }
    out.push(line);
    for (const m of line.matchAll(/(?<!<)<<(-?)\s*(['"]?)([A-Za-z_]\w*)\2/g)) ends.push({ tabs: !!m[1], word: m[3] });
  }
  return { script: out.join('\n'), body: bodies.join('\n') };
}

// Splits into simple commands: { words, redirects }.
function parse(src) {
  const cmds = [];
  let words = [];
  let redirects = [];
  let word = null;
  let wantTarget = false;
  let wantInput = false; // the next word is an input file or heredoc marker
  const endWord = () => {
    if (word === null) return;
    if (wantTarget) redirects.push(word); else if (!wantInput) words.push(word);
    word = null;
    wantTarget = false;
    wantInput = false;
  };
  const endCmd = () => {
    endWord();
    if (words.length || redirects.length) cmds.push({ words, redirects });
    words = [];
    redirects = [];
    wantTarget = false;
    wantInput = false;
  };
  const s = src.replace(/\\\n/g, ' ');
  for (let i = 0; i < s.length; i++) {
    const c = s[i];
    if (c === "'") {
      const j = s.indexOf("'", i + 1);
      if (j < 0) block('unbalanced quote in the command.');
      word = (word ?? '') + s.slice(i + 1, j);
      i = j;
    } else if (c === '"') {
      word ??= '';
      for (i++; i < s.length && s[i] !== '"'; i++) {
        if (s[i] === '\\' && '"\\$`'.includes(s[i + 1])) i++;
        word += s[i];
      }
      if (i >= s.length) block('unbalanced quote in the command.');
      for (const m of word.matchAll(/\$\(([^()]*)\)|`([^`]*)`/g)) cmds.push(...parse(m[1] ?? m[2]));
    } else if (c === '\\') {
      word = (word ?? '') + (s[++i] ?? '');
    } else if (c === '#' && word === null) {
      while (i + 1 < s.length && s[i + 1] !== '\n') i++;
    } else if (c === '>') {
      if (word !== null && /^\d+$/.test(word)) word = null;
      endWord();
      if (s[i + 1] === '>' || s[i + 1] === '|') i++;
      const dup = /^&(\d+|-)/.exec(s.slice(i + 1));
      if (dup) i += dup[0].length;
      else {
        if (s[i + 1] === '&') i++;
        wantTarget = true;
      }
    } else if (c === '&' && s[i + 1] === '>') {
      endWord();
    } else if (c === '<') {
      endWord();
      while (s[i + 1] === '<') i++;
      if (s[i + 1] === '-') i++;
      wantInput = true;
    } else if (c === '$' && s[i + 1] === '(') {
      word = `${word ?? ''}$`;
      if (wantTarget) endWord();
      endCmd();
      i++;
    } else if (';|&\n()`'.includes(c)) {
      endCmd();
    } else if (/\s/.test(c)) {
      endWord();
    } else {
      word = (word ?? '') + c;
    }
  }
  endCmd();
  return cmds;
}

const PREFIXES = new Set(['sudo', 'env', 'nohup', 'time', 'command', 'exec', 'nice', 'xargs', 'builtin',
  'then', 'do', 'else', 'if', 'while', 'until', '!', '{']);
const INTERPRETERS = /^(python[\d.]*|node|perl|ruby)$/;
const SHELLS = /^(ba|z|da)?sh$/;
const GIT_READ = new Set(['diff', 'log', 'show', 'status', 'blame', 'ls-files', 'rev-parse', 'grep', 'describe', 'shortlog']);
const SAFE = new Set(['ls', 'cat', 'head', 'tail', 'wc', 'grep', 'rg', 'cut', 'pwd', 'cd', 'echo', 'printf',
  'diff', 'file', 'stat', 'true', 'test', '[']);

const operands = (args) => {
  const end = args.indexOf('--');
  if (end < 0) return args.filter((a) => !a.startsWith('-'));
  return [...args.slice(0, end).filter((a) => !a.startsWith('-')), ...args.slice(end + 1)];
};

// The files sed edits: its operands without the script, which is either the value
// of -e/-f or, if neither is given, the first operand. In "-ie" the e is a suffix of -i.
function sedFiles(args) {
  const rest = [];
  let scriptGiven = false;
  for (let i = 0; i < args.length; i++) {
    if (args[i] === '--') {
      rest.push(...args.slice(i));
      break;
    }
    if (/^(-[nrEsuz]*[ef]|--expression|--file)$/.test(args[i])) {
      scriptGiven = true;
      i++; // skip its value
    } else {
      if (/^(-[nrEsuz]*[ef].|--(expression|file)=)/.test(args[i])) scriptGiven = true;
      rest.push(args[i]);
    }
  }
  return operands(rest).slice(scriptGiven ? 0 : 1);
}

function gitSplit(args) {
  let i = 0;
  let dir = null;
  while (i < args.length && args[i].startsWith('-')) {
    if (args[i] === '-C') dir = args[i + 1];
    i += args[i] === '-C' || args[i] === '-c' ? 2 : 1;
  }
  return { sub: args[i], rest: args.slice(i + 1), dir };
}

// Read-only agents: only commands known not to write.
function checkReadOnlyCommand(name, args, role) {
  const no = (why = 'is not on the read-only list') => block(`${role} is read-only: "${name}" ${why}.`);
  const has = (rx) => args.some((a) => rx.test(a));
  if (name === 'npx') return checkReadOnlyCommand(args[0] ?? '', args.slice(1), role);
  if (name === 'git') {
    if (!GIT_READ.has(gitSplit(args).sub) || has(/^--(output|ext-diff)|^-O|^--open-files/)) no();
  } else if (name === 'find') {
    if (has(/^-(delete|exec|execdir|ok|okdir|fprint.*|fls)$/)) no('may not modify or execute');
  } else if (name === 'ruff') {
    const lint = args[0] === 'check' && !has(/^--(fix|unsafe-fixes|add-noqa|output-file)|^-o/);
    const format = args[0] === 'format' && has(/^--(check|diff)$/);
    if (!lint && !format) no('may only run as "check" or "format --check"');
  } else if (name === 'eslint') {
    if (has(/^--(fix|output-file|cache|init)|^-o/)) no('may not write');
  } else if (name === 'tsc') {
    if (!args.includes('--noEmit')) no('needs --noEmit');
  } else if (name === 'mypy' || name === 'pyright') {
    if (has(/report|^--install-types|^--createstub/)) no('may not write');
  } else if (name === 'rg') {
    if (has(/^--pre/)) no('may not execute programs');
  } else if (!SAFE.has(name)) no();
}

function checkGit(args, role, cwd) {
  const { sub, rest, dir } = gitSplit(args);
  if (!sub) return;
  if (SCOPED[role] && !GIT_READ.has(sub)) block(`${role} may not run "git ${sub}".`);
  const at = dir ? path.resolve(cwd, dir) : cwd;
  const paths = operands(rest);
  const has = (rx) => rest.some((a) => rx.test(a));
  const wipes = (target) => coversRaw(relative(real(target, at)));
  const refuse = () => block(`"git ${sub}" here could change or delete files in ${RAW}/. Limit it to other paths, or run it yourself.`);
  if (sub === 'add') {
    for (const p of paths) {
      if (SECRET_NAMES.some((rx) => rx.test(path.basename(p)))) block(`${p} looks like a secrets file and may not be staged.`);
    }
  } else if (sub === 'rm' || sub === 'mv') {
    if (!rest.includes('--cached')) paths.forEach((p) => checkWrite(p, 'change', role, at));
  } else if (sub === 'clean') {
    if (!has(/^(-[a-z]*n[a-z]*|--dry-run)$/i) && (paths.length === 0 || paths.some(wipes))) refuse();
  } else if (sub === 'reset') {
    if (rest.includes('--hard')) refuse();
  } else if (sub === 'stash') {
    if (has(/^(-[a-z]*[ua][a-z]*|--include-untracked|--all)$/)) refuse();
  } else if (sub === 'checkout' || sub === 'restore') {
    if (has(/^(-f|--force)$/) || paths.some(wipes)) refuse();
  }
}

function checkInline(code, role) {
  if (SCOPED[role]) block(`${role} may not run inline code; put it in a script file inside its write scope.`);
  if (/results[\\/]+raw/.test(code)
    && /\b(unlink|remove|rename|replace|rmtree|rmSync|truncate|writeFile\w*|appendFile\w*|write_text|write_bytes|to_csv)\b|open\([^)]*,\s*['"][wa+]/.test(code)) {
    block(`inline code appears to write in ${RAW}/, which is append-only.`);
  }
}

function checkShell(command, role, startCwd, original = command) {
  let cwd = startCwd;
  const { script, body } = splitHeredocs(command);
  for (const { words, redirects } of parse(script)) {
    let i = 0;
    while (i < words.length && (PREFIXES.has(words[i]) || /^\w+=/.test(words[i])
      || (i > 0 && words[i].startsWith('-')))) i++;
    const name = path.basename(words[i] ?? '');
    const args = words.slice(i + 1);
    const write = (t, kind) => checkWrite(t, kind, role, cwd);

    redirects.forEach((t) => write(t, 'create'));
    if (!name) continue;
    if (READ_ONLY.has(role)) {
      checkReadOnlyCommand(name, args, role);
      continue;
    }

    const files = operands(args);
    if (name === 'cd') {
      if (files[0] && !/[$`]/.test(files[0])) cwd = path.resolve(cwd, files[0].replace(/^~(?=\/|$)/, process.env.HOME ?? '~'));
    } else if (SHELLS.test(name)) {
      const c = args.findIndex((a) => /^-[a-z]*c$/.test(a));
      if (c >= 0) checkShell(args[c + 1] ?? '', role, cwd);
      else if (files.length === 0) {
        checkInline(original, role);
        if (body) checkShell(body, role, cwd);
      }
    } else if (INTERPRETERS.test(name)) {
      if (name === 'perl' && args.some((a) => /^-\w*i/.test(a))) files.slice(1).forEach((f) => write(f, 'change'));
      const c = args.findIndex((a) => /^(-c|-e|-p|-pe|-ne|--eval|--print)$/.test(a));
      if (c >= 0) checkInline(args[c + 1] ?? '', role);
      else if (files.length === 0 && !args.some((a) => /^(-m|-V|-v|--version|--test)$/.test(a))) checkInline(original, role);
    } else if (['rm', 'rmdir', 'unlink', 'shred', 'truncate'].includes(name)) {
      files.forEach((f) => write(f, 'change'));
    } else if (name === 'chmod' || name === 'chown') {
      files.slice(1).forEach((f) => write(f, 'change'));
    } else if (['touch', 'tee', 'mkdir'].includes(name)) {
      files.forEach((f) => { if (!(name === 'mkdir' && isDir(path.resolve(cwd, f)))) write(f, 'create'); });
    } else if (name === 'dd') {
      args.filter((a) => a.startsWith('of=')).forEach((a) => write(a.slice(3), 'create'));
    } else if (name === 'sed') {
      if (args.some((a) => /^(-[a-zA-Z]*i|--in-place)/.test(a))) {
        sedFiles(args).forEach((f) => write(f, 'change'));
      }
    } else if (['cp', 'mv', 'install', 'ln', 'rsync'].includes(name)) {
      const t = args.findIndex((a) => a === '-t' || a === '--target-directory');
      const dest = t >= 0 ? args[t + 1] : files.at(-1);
      const sources = t >= 0 ? files.filter((f) => f !== dest) : files.slice(0, -1);
      if (name === 'mv') sources.forEach((f) => write(f, 'change'));
      if (dest && sources.length) {
        const intoDir = isDir(path.resolve(cwd, dest)) || dest.endsWith('/');
        sources.forEach((f) => write(intoDir ? path.join(dest, path.basename(f)) : dest, 'create'));
        if (name === 'rsync' && args.some((a) => a.startsWith('--delete'))) write(dest, 'change');
      }
    } else if (name === 'find') {
      if (args.some((a) => /^-(delete|exec|execdir|ok|okdir)$/.test(a))) {
        const stop = args.findIndex((a) => /^[-(!]/.test(a));
        const roots = args.slice(0, stop < 0 ? undefined : stop);
        const reads = args.some((a, k) => /^-exec/.test(a) && SAFE.has(args[k + 1])) && !args.includes('-delete');
        if (!reads) (roots.length ? roots : ['.']).forEach((f) => write(f, 'change'));
      }
    } else if (name === 'git') {
      checkGit(args, role, cwd);
    }
  }
}

// ---------- entry ----------

function check(input, roleArg) {
  if (!input || typeof input.tool_name !== 'string' || typeof input.tool_input !== 'object' || !input.tool_input) {
    block('the hook received an unexpected input format.');
  }
  const { tool_name: tool, tool_input: args } = input;
  const role = roleArg || input.agent_type || 'main';
  const cwd = input.cwd || ROOT;

  if (['Write', 'Edit', 'MultiEdit', 'NotebookEdit'].includes(tool)) {
    const target = args.file_path ?? args.notebook_path;
    if (typeof target !== 'string' || !target) block(`${tool} has no file path.`);
    // File tools take literal names, so "$" is not a variable here.
    checkWrite(target.replace(/[$`]/g, '_'), tool === 'Write' ? 'create' : 'change', role, cwd);
    checkContent([args.content, args.new_string, args.new_source, ...(args.edits ?? []).map((e) => e.new_string)]
      .filter(Boolean).join('\n'));
  } else if (tool === 'Bash' || tool === 'Monitor') {
    const command = args.command;
    if (typeof command !== 'string') {
      if (tool === 'Monitor') return;
      block('Bash has no command.');
    }
    checkContent(command);
    checkShell(command, role, cwd);
  } else if (tool === 'PowerShell') {
    const command = String(args.command ?? '');
    if (READ_ONLY.has(role) || SCOPED[role]) block(`${role} must use Bash, whose commands this hook can check.`);
    checkContent(command);
    if (/results[\\/]+raw|\.env\b/i.test(command)
      && /\b(Remove|Set|Add|Move|Rename|Clear|Copy|New)-|\b(rm|del|erase|mv|move|ren|cp|copy)\b|Out-File|>/i.test(command)) {
      block(`this command may change ${RAW}/ or a secrets file.`);
    }
  }
}

try {
  check(JSON.parse(fs.readFileSync(0, 'utf8')), process.argv[2]);
} catch (e) {
  // Any failure blocks: a broken guard must not look like permission.
  process.stderr.write(`protect-paths: ${e instanceof Blocked ? e.message : `hook error, blocked: ${e.message}`}\n`);
  process.exit(2);
}

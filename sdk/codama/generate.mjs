// Codama codegen for the Dropset clients.
//
// Pipeline (interface/sdk.md § SDK, spine A): the checked-in `anchor-next`
// IDL -> a Codama tree -> TypeScript (`@solana/kit`) and Rust clients
// (instruction builders, account / event codecs, PDA helpers).
//
// Regenerate with `make sdk` (or `pnpm generate` here) after `make idl`.

import { readdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  arrayTypeNode,
  bottomUpTransformerVisitor,
  createFromRoot,
  definedTypeNode,
  fixedCountNode,
  numberTypeNode,
} from 'codama';
import { rootNodeFromAnchor } from '@codama/nodes-from-anchor';
import { renderVisitor as renderJavaScript } from '@codama/renderers-js';
import { renderVisitor as renderRust } from '@codama/renderers-rust';

const here = dirname(fileURLToPath(import.meta.url));
const repoRoot = join(here, '..', '..');
const idlPath = join(repoRoot, 'sdk', 'idl', 'dropset.json');

const idl = inlineTypeAliases(JSON.parse(readFileSync(idlPath, 'utf8')));
const codama = createFromRoot(rootNodeFromAnchor(idl));

/**
 * Inline the IDL's type aliases before Codama reads it.
 *
 * anchor-next emits each Pod wrapper (`PodU64`, `PodU32`, ...) as a
 * `{ kind: "type", alias: <primitive> }` defined type — the IDL spec's
 * `IdlTypeDefTy::Type` — which `@codama/nodes-from-anchor` does not
 * recognize (it knows only the older `{ kind: "alias", value }`). The
 * wrappers are an on-chain alignment detail with the same bytes as their
 * primitive, so replace every reference with the aliased type and drop
 * the alias definitions: the clients keep plain `u64` / `bigint` fields.
 */
function inlineTypeAliases(idl) {
  const aliases = new Map(
    idl.types.filter((t) => t.type.kind === 'type').map((t) => [t.name, t.type.alias]),
  );
  const resolve = (node) => {
    if (Array.isArray(node)) return node.map(resolve);
    if (node === null || typeof node !== 'object') return node;
    const name = node.defined?.name;
    if (aliases.has(name)) return resolve(aliases.get(name));
    return Object.fromEntries(Object.entries(node).map(([k, v]) => [k, resolve(v)]));
  };
  return resolve({ ...idl, types: idl.types.filter((t) => !aliases.has(t.name)) });
}

/** Levels per side of a `LiquidityProfile` — the program's `N_LEVELS`. */
const N_LEVELS = 8;
/**
 * On-wire width of one `Level`: `price_offset_ppm` u32, `flip_spread_ppm` u32,
 * `size_bps` u16, and a per-domain expiry offset each
 * (`expiry_offset_secs` / `_slots`, u32). Every field is alignment-1, so
 * the struct is byte-packed.
 */
const LEVEL_BYTES = 4 + 4 + 2 + 4 + 4;
/** Serialized `LiquidityProfile`: both sides' level arrays, back to back. */
const PROFILE_BYTES = 2 * N_LEVELS * LEVEL_BYTES;

// The renderers emit codecs for `definedTypes` but not for `program.events`,
// so every `#[event]` in the IDL would otherwise go without a codec.
// interface/events.md §1/§2 puts event decoding in the SDK's remit (a consumer
// strips the `[tag][discriminator]` envelope, then the Codama struct codec
// decodes the borsh body). Inject each event's struct
// as a defined type — dropping the discriminator prefix, since the codec
// decodes the body only — so `getDepositEventDecoder` etc. are generated.
codama.update(
  bottomUpTransformerVisitor([
    {
      select: '[programNode]',
      transform: (program) => {
        const eventTypes = (program.events ?? []).map((e) => {
          const struct = e.data.kind === 'hiddenPrefixTypeNode' ? e.data.type : e.data;
          return definedTypeNode({ name: e.name, type: struct, docs: e.docs ?? [] });
        });
        return { ...program, definedTypes: [...program.definedTypes, ...eventTypes] };
      },
    },
  ]),
);

// `Price` is a u32 decimal-float comparison key; the IDL surfaces it as a
// one-field tuple struct, which Codama would render as a tuple type.
// Remap the defined type to its bare wire form — a `u32` — because the
// human-facing decimal codec (bits <-> value) is layered by hand in each
// client's `price` module, keyed off these raw bits.
codama.update(
  bottomUpTransformerVisitor([
    {
      select: '[definedTypeNode]price',
      transform: (node) => ({ ...node, type: numberTypeNode('u32') }),
    },
  ]),
);

// `set_liquidity_profile`'s `profile_bytes: [u8; PROFILE_BYTES]` must match
// the serialized LiquidityProfile. The IDL carries the length; fail the
// generation if it ever disagrees with the hand-derived width, since a
// mismatch is a silent wire-format break rather than a build error. The
// value has moved twice already (160 → 224, when per-level expiry gained
// its second domain; 224 → 288, when each level gained its flip spread).
const profileArg = idl.instructions
  .find((ix) => ix.name === 'set_liquidity_profile')
  ?.args.find((arg) => arg.name === 'profile_bytes');
const profileLen = profileArg?.type?.array?.[1];
if (profileLen !== PROFILE_BYTES) {
  throw new Error(
    `set_liquidity_profile.profile_bytes should be [u8; ${PROFILE_BYTES}] in the IDL, found ${JSON.stringify(profileArg?.type)}`,
  );
}
// Codama renders an IDL `[u8; N]` as fixed bytes (`ReadonlyUint8Array` in
// TS); the clients take the profile as a u8 array (`Array<number>`), so
// keep it an array node of the same width.
codama.update(
  bottomUpTransformerVisitor([
    {
      select: '[instructionArgumentNode]profileBytes',
      transform: (node) => ({
        ...node,
        type: arrayTypeNode(numberTypeNode('u8'), fixedCountNode(PROFILE_BYTES)),
      }),
    },
  ]),
);

// An async builder resolves a defaulted PDA account (registry, event
// authority, market, vault depositor) by calling the linked `find*Pda`
// helper with its seeds and *no* program address, so the derivation falls
// back to the IDL's localnet id even when the builder was handed the mainnet
// one. Inline each link to this program's own PDA node instead: the
// renderer then derives it with `getProgramDerivedAddress({ programAddress,
// … })`, against the program address the builder itself resolved.
const rootProgram = codama.getRoot().program;
const programPdas = new Map(rootProgram.pdas.map((pda) => [pda.name, pda]));
codama.update(
  bottomUpTransformerVisitor([
    {
      select: '[pdaValueNode]',
      transform: (node) => {
        if (node.pda.kind !== 'pdaLinkNode') return node;
        const linked = node.pda.program?.name;
        if (linked && linked !== rootProgram.name) return node;
        const pda = programPdas.get(node.pda.name);
        if (!pda || pda.programId) return node;
        return { ...node, pda };
      },
    },
  ]),
);

// An `address = registry.default_fee_config.mint` constraint lands in the
// IDL as an account `address`, which Codama turns into a literal public-key
// default: the TS builder sent the field path itself as the key, and the
// Rust builder's `pubkey!` of it panicked. Drop any default that is not a
// base58 address, making the account a required input: the value lives
// on-chain, not in the IDL.
const BASE58_ADDRESS = /^[1-9A-HJ-NP-Za-km-z]{32,44}$/;
codama.update(
  bottomUpTransformerVisitor([
    {
      select: '[instructionAccountNode]',
      transform: (node) => {
        const value = node.defaultValue;
        if (value?.kind !== 'publicKeyValueNode' || BASE58_ADDRESS.test(value.publicKey)) {
          return node;
        }
        return { ...node, defaultValue: undefined };
      },
    },
  ]),
);

/**
 * Make the program address a required input of the generated TS client.
 *
 * The program is deployed at a different address per cluster, but the
 * renderer makes `config.programAddress` optional everywhere and defaults
 * it to the IDL's localnet id, so a caller that forgets it gets a
 * localnet-addressed instruction or PDA on mainnet with nothing to say so.
 * renderers-js has no option to make the config required, and a
 * hand-written wrapper would have to restate each builder's generic
 * signature, so this rewrites the rendered text instead. It rewrites four
 * sites: builder configs, PDA-finder configs, the parsers' absent-optional
 * sentinel (the instruction's own program, not the localnet id), and
 * `isDropsetError`, which gains a `programAddress` parameter.
 *
 * Every rewrite is a match with the count the file calls for, and a miss
 * throws; a closing scan then refuses any localnet fallback left anywhere in
 * the tree. A renderer bump that changes the shape fails generation rather
 * than silently restoring the default.
 */
function requireTsProgramAddress(outDir) {
  // `from` is a string or a global RegExp; `count` is the expected number of
  // matches.
  const rewrite = (path, rules) => {
    let text = readFileSync(path, 'utf8');
    for (const { from, to, count } of rules) {
      const hits =
        typeof from === 'string'
          ? text.split(from).length - 1
          : (text.match(from) ?? []).length;
      if (hits !== count) {
        throw new Error(`${path}: ${hits} match(es) of ${from}, expected ${count}`);
      }
      text =
        typeof from === 'string' ? text.split(from).join(to) : text.replace(from, to);
    }
    writeFileSync(path, text);
  };
  const sources = (dir) =>
    readdirSync(join(outDir, dir))
      .filter((f) => f.endsWith('.ts') && f !== 'index.ts')
      .map((f) => join(outDir, dir, f));

  for (const path of sources('instructions')) {
    // One sync builder, plus an async one when the instruction has PDA or
    // other async defaults; the parser has the sentinel only when the
    // instruction has an optional account.
    const text = readFileSync(path, 'utf8');
    const builders = (text.match(/^export (async )?function get\w+Instruction(Async)?</gm) ?? [])
      .length;
    const optional = text.includes('const getNextOptionalAccount = ') ? 1 : 0;
    rewrite(path, [
      {
        from: 'config?: { programAddress?: TProgramAddress } )',
        to: 'config: { programAddress: TProgramAddress } )',
        count: builders,
      },
      {
        from: 'const programAddress = config?.programAddress ?? DROPSET_PROGRAM_ADDRESS;',
        to: 'const programAddress = config.programAddress;',
        count: builders,
      },
      {
        from: 'accountMeta.address === DROPSET_PROGRAM_ADDRESS ? undefined',
        to: 'accountMeta.address === instruction.programAddress ? undefined',
        count: optional,
      },
    ]);
  }

  for (const path of sources('pdas')) {
    rewrite(path, [
      {
        from: /const \{ programAddress = '\w+' as Address<'\w+'> \} = config;/g,
        to: 'const { programAddress } = config;',
        count: 1,
      },
      {
        from: 'config: { programAddress?: Address | undefined } = {}): Promise<',
        to: 'config: { programAddress: Address }): Promise<',
        count: 1,
      },
    ]);
  }

  rewrite(join(outDir, 'errors', 'dropset.ts'), [
    {
      from: "import { DROPSET_PROGRAM_ADDRESS } from '../programs';\n",
      to: '',
      count: 1,
    },
    {
      from: '    transactionMessage: { instructions: Record<number, { programAddress: Address }> },\n',
      to: '    transactionMessage: { instructions: Record<number, { programAddress: Address }> },\n    programAddress: Address,\n',
      count: 1,
    },
    {
      from: 'transactionMessage, DROPSET_PROGRAM_ADDRESS, code)',
      to: 'transactionMessage, programAddress, code)',
      count: 1,
    },
  ]);

  // Whatever the renderer emitted, the localnet id may survive only as the
  // constant's own definition, its imports, and type-level defaults. Any
  // other use, an optional program address, or a no-config PDA call is a
  // fallback the rules above missed.
  const fallback =
    /(?<!typeof |import \{ |export const )DROPSET_PROGRAM_ADDRESS|programAddress\?:|await find\w+Pda\(/;
  for (const dir of ['instructions', 'pdas', 'errors', 'accounts', 'programs']) {
    for (const path of sources(dir)) {
      const hit = readFileSync(path, 'utf8').match(fallback);
      if (hit) throw new Error(`${path}: localnet fallback survives: ${hit[0]}`);
    }
  }
}

const tsOut = join(repoRoot, 'sdk', 'ts', 'src', 'generated');
const rustCrate = join(repoRoot, 'sdk', 'rs');
const rustOut = join(rustCrate, 'src', 'generated');

// Neither client is formatted here: Codama's bundled formatters don't
// match the repo's tools (its rustfmt diverges from `cargo fmt`). The
// `make sdk` target runs `cargo fmt` after this so the generated Rust
// lands in canonical `cargo fmt` form — clean under the rustfmt hook and
// reproducible by the SDK CI gate. TS is left raw: biome lints only
// frontend/, and raw output is still deterministic.
// The renderer writes asynchronously; await it so the rewrite below finds
// the files.
await codama.accept(renderJavaScript(tsOut, { formatCode: false }));
requireTsProgramAddress(tsOut);
// Awaited: the renderer may write asynchronously, and the rewrite below must
// see its output, not the previous run's.
await codama.accept(
  renderRust(rustOut, { formatCode: false, crateFolder: rustCrate }),
);

// The Rust renderer hard-codes the program id as `crate::DROPSET_ID`, the
// localnet id, and has no option to take it at runtime. That id's secret is
// committed, so a client that forgets to pick its cluster would sign for a
// program anyone can deploy. Rewrite each client-side builder to take a
// `crate::Deployment` as its first argument and aim at its id, so forgetting
// is a compile error. The CPI half below `<Name>CpiAccounts` already carries
// the program as an account, so it aims at that instead — which makes the
// invoked program caller-supplied: an on-chain caller must constrain that
// account to the Dropset id for its cluster before invoking.
const deploymentParam = 'deployment: crate::Deployment';
// The localnet id's address as the renderer itself declares it, so the
// leftover check below catches a literal as well as the constant's name.
const localnetId = readFileSync(join(rustOut, 'programs.rs'), 'utf8').match(
  /DROPSET_ID: Pubkey = pubkey!\("(\w+)"\)/,
)?.[1];
if (!localnetId) throw new Error('programs.rs: no DROPSET_ID declaration');

// An `#[event_cpi]` instruction also carries the program and its event
// authority as accounts, which the renderer leaves caller-supplied with no
// tie to the deployment the builder aims at. On-chain rejects a mismatch,
// but only after the transaction is signed and sent. So `<Name>Builder`
// defaults both from the deployment (an explicit setter still overrides,
// for tests), and the accounts struct's `instruction_with_remaining_accounts`,
// which every path ends in, panics on a mismatch before an instruction
// exists — the same local refusal as the remaining setters' `is not set`
// panics. Each also gains a `try_` twin returning the mismatch as an error
// (`withTryBuilders` below).
const eventAuthority = 'crate::cluster::event_authority(&deployment.program_id())';
function selfCpiAccountsFromDeployment(file, client) {
  const hasEventAuthority = /pub event_authority: solana_pubkey::Pubkey,/.test(client);
  const hasProgram = /pub program: solana_pubkey::Pubkey,/.test(client);
  if (hasEventAuthority !== hasProgram) {
    throw new Error(`${file}: event_authority without program, or the reverse`);
  }
  if (!hasEventAuthority) return client;
  const eventAuthorityDefault = `self.event_authority.unwrap_or_else(|| ${eventAuthority})`;
  const programDefault = 'self.program.unwrap_or(deployment.program_id())';
  const defaulted = client
    .replace('self.event_authority.expect("event_authority is not set")', eventAuthorityDefault)
    .replace('self.program.expect("program is not set")', programDefault);
  // These messages open `SelfCpiAccountMismatch`'s Display in
  // sdk/rs/src/cluster.rs; edit them together.
  const checked = defaulted.replace(
    /(pub fn instruction_with_remaining_accounts\(&self, deployment: crate::Deployment,[^{]*\{)/,
    `$1
        assert_eq!(self.program, deployment.program_id(), "program account is not the {deployment:?} program id");
        assert_eq!(self.event_authority, ${eventAuthority}, "event_authority is not the {deployment:?} program's event authority");`,
  );
  if (!defaulted.includes(eventAuthorityDefault) || !defaulted.includes(programDefault)) {
    throw new Error(`${file}: a self-CPI account did not take its deployment default`);
  }
  if (checked === defaulted) {
    throw new Error(`${file}: no accounts-struct builder to cross-check in`);
  }
  return withTryBuilders(file, checked);
}

// The span `[start, end)` of the first `pub fn <name>(` at or after `from`
// whose signature matches `signature`, through its body's closing brace.
// Braces inside string literals are skipped.
function fnSpan(source, signature, from = 0) {
  signature.lastIndex = from;
  const match = signature.exec(source);
  if (!match) return null;
  const open = source.indexOf('{', match.index + match[0].length - 1);
  let depth = 0;
  for (let i = open; i < source.length; i++) {
    const ch = source[i];
    if (ch === '"') {
      for (i++; source[i] !== '"'; i++) if (source[i] === '\\') i++;
    } else if (ch === '{') {
      depth++;
    } else if (ch === '}' && --depth === 0) {
      return [match.index, i + 1];
    }
  }
  throw new Error(`unbalanced braces after ${match[0]}`);
}

// A panic is the wrong refusal for a caller whose self-CPI accounts arrive
// from configuration or received data, so each panicking builder gains a
// `try_` twin returning `crate::cluster::SelfCpiAccountMismatch`. The
// accounts struct's pair checks through `check_self_cpi_accounts` and then
// calls the panicking form, which is left byte-for-byte as rendered (its
// asserts then cannot fire); the `<Name>Builder` twin is its `instruction`
// with the last call swapped for the accounts struct's `try_` form. Only the
// mismatch is returned: an unset account still panics, as in `instruction`.
const instructionType = 'solana_instruction::Instruction';
const tryReturn = `Result<${instructionType}, crate::cluster::SelfCpiAccountMismatch>`;
const tryDoc = (form) =>
  `/// [\`Self::${form}\`], returning a self-CPI account that does not match
    /// \`deployment\` as an error instead of panicking.
    `;
function tryTwin(fnText, name) {
  const renamed = fnText.replace(`pub fn ${name}(`, `pub fn try_${name}(`);
  const retyped = renamed.replace(`-> ${instructionType}`, `-> ${tryReturn}`);
  if (retyped === renamed || renamed === fnText) {
    throw new Error(`${name}: no signature to make a try_ twin of`);
  }
  return `${tryDoc(name)}${retyped}`;
}
function insertAfter(source, [, end], text) {
  return `${source.slice(0, end)}\n    ${text}${source.slice(end)}`;
}
function withTryBuilders(file, client) {
  const accountsIx = /pub fn instruction\(&self, deployment: crate::Deployment\b/g;
  const withRemaining = /pub fn instruction_with_remaining_accounts\(&self, deployment: crate::Deployment\b/g;
  let out = client;

  // The accounts struct's `instruction` forwards to its remaining-accounts
  // form; its twin forwards to that form's twin.
  const ixSpan = fnSpan(out, accountsIx);
  if (!ixSpan) throw new Error(`${file}: no accounts-struct instruction`);
  const ixTwin = tryTwin(out.slice(...ixSpan), 'instruction').replace(
    'self.instruction_with_remaining_accounts(',
    'self.try_instruction_with_remaining_accounts(',
  );
  if (!ixTwin.includes('self.try_instruction_with_remaining_accounts(')) {
    throw new Error(`${file}: the accounts-struct instruction does not forward`);
  }
  out = insertAfter(out, ixSpan, ixTwin);

  const wraSpan = fnSpan(out, withRemaining);
  if (!wraSpan) throw new Error(`${file}: no accounts-struct remaining-accounts builder`);
  const wra = out.slice(...wraSpan);
  const params = wra.slice(wra.indexOf('(') + 1, wra.indexOf(')'));
  const names = params
    .split(',')
    .map((param) => param.trim())
    .filter((param) => param && param !== '&self')
    .map((param) => param.split(':')[0].trim());
  const signature = tryTwin(wra.slice(0, wra.indexOf('{') + 1), 'instruction_with_remaining_accounts');
  const wraTwin = `${signature}
        crate::cluster::check_self_cpi_accounts(deployment, self.program, self.event_authority)?;
        Ok(self.instruction_with_remaining_accounts(${names.join(', ')}))
    }`;
  out = insertAfter(out, wraSpan, wraTwin);

  // `<Name>Builder::instruction`, searched for past the accounts struct's
  // impl: an instruction with no args gives the accounts struct's
  // `instruction` this same signature.
  const builderIx = /pub fn instruction\(&self, deployment: crate::Deployment\s*\)/g;
  const builderSpan = fnSpan(out, builderIx, out.indexOf(wraTwin) + wraTwin.length);
  if (!builderSpan) throw new Error(`${file}: no <Name>Builder instruction`);
  const builder = out.slice(...builderSpan);
  // Its body is copied, so it keeps the `#[allow(..)]` lints the
  // renderer put on the original (`clone_on_copy` on the args).
  // Only that one is expected: a broader allow from a later renderer must
  // fail here, loudly, rather than be inherited silently.
  const attrs = out.slice(0, builderSpan[0]).match(/(?:#\[allow\([^)]*\)\]\s*)*$/)[0].trim();
  const copied = attrs.match(/#\[allow\([^)]*\)\]/g) ?? [];
  const unexpected = copied.filter((attr) => attr !== '#[allow(clippy::clone_on_copy)]');
  if (unexpected.length) {
    throw new Error(`${file}: unexpected lint allow to copy onto try_instruction: ${unexpected.join(' ')}`);
  }
  const builderTwin = tryTwin(builder, 'instruction').replace(
    'pub fn try_instruction(',
    `${attrs ? `${attrs}\n    ` : ''}pub fn try_instruction(`,
  ).replace(
    '.instruction_with_remaining_accounts(',
    '.try_instruction_with_remaining_accounts(',
  );
  if (!builderTwin.includes('.try_instruction_with_remaining_accounts(')) {
    throw new Error(`${file}: the <Name>Builder instruction does not end in the accounts struct`);
  }
  return insertAfter(out, builderSpan, builderTwin);
}

const instructionsOut = join(rustOut, 'instructions');
for (const file of readdirSync(instructionsOut)) {
  if (!file.endsWith('.rs') || file === 'mod.rs') continue;
  const path = join(instructionsOut, file);
  const source = readFileSync(path, 'utf8');
  const cpiAt = source.search(/pub struct \w+CpiAccounts\b/);
  if (cpiAt === -1) {
    throw new Error(`${file}: no CpiAccounts struct to split on`);
  }
  const rewrittenClient = source
    .slice(0, cpiAt)
    .replace(
      /pub fn instruction\(\s*&self/g,
      `pub fn instruction(&self, ${deploymentParam}`,
    )
    .replace(
      /pub fn instruction_with_remaining_accounts\(\s*&self\s*,/g,
      `pub fn instruction_with_remaining_accounts(&self, ${deploymentParam},`,
    )
    .replace(
      /\.instruction_with_remaining_accounts\(/g,
      '.instruction_with_remaining_accounts(deployment, ',
    )
    .replaceAll('crate::DROPSET_ID', 'deployment.program_id()');
  const client = selfCpiAccountsFromDeployment(file, rewrittenClient);
  const cpi = source
    .slice(cpiAt)
    .replaceAll('crate::DROPSET_ID', '*self.__program.key');
  // An accounts struct's two builders plus the `<Name>Builder` one: fewer
  // means the renderer's output moved and the rewrite missed a path.
  // Counted before the self-CPI `try_` twins, which add their own.
  const rewritten = rewrittenClient.split(deploymentParam).length - 1;
  if (rewritten !== 3) {
    throw new Error(`${file}: rewrote ${rewritten} builders, expected 3`);
  }
  // The localnet id left behind, by name under another path or as its
  // literal address, would be a builder that takes a deployment and ignores
  // it. (An alias of another name is the one shape this cannot see.)
  const rewrittenSource = client + cpi;
  if (/DROPSET_ID/.test(rewrittenSource) || rewrittenSource.includes(localnetId)) {
    throw new Error(`${file}: the localnet id survived the rewrite`);
  }
  writeFileSync(path, client + cpi);
}

console.log('Generated TypeScript client ->', tsOut);
console.log('Generated Rust client       ->', rustOut);

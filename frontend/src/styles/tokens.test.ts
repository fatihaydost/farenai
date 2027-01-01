import { describe, expect, it } from "vitest";

interface NodeFsModule {
  existsSync(path: string): boolean;
  readFileSync(path: string): Uint8Array;
  readFileSync(path: string, encoding: "utf8"): string;
  readdirSync(path: string): string[];
}

interface NodePathModule {
  dirname(path: string): string;
  resolve(...segments: string[]): string;
}

interface NodeUrlModule {
  fileURLToPath(url: string): string;
}

interface TestFs {
  fs: NodeFsModule;
  path: NodePathModule;
  frontendRoot: string;
  stylesDir: string;
  publicFontsDir: string;
  publicBrandDir: string;
  indexHtmlPath: string;
  tokensCssPath: string;
  appCssPath: string;
}

async function loadTestFs(): Promise<TestFs> {
  const fsSpec = ["node", "fs"].join(":");
  const pathSpec = ["node", "path"].join(":");
  const urlSpec = ["node", "url"].join(":");
  const [fs, path, url] = (await Promise.all([
    import(/* @vite-ignore */ fsSpec),
    import(/* @vite-ignore */ pathSpec),
    import(/* @vite-ignore */ urlSpec),
  ])) as [NodeFsModule, NodePathModule, NodeUrlModule];

  const stylesDir = path.dirname(url.fileURLToPath(import.meta.url));
  const frontendRoot = path.resolve(stylesDir, "../..");
  return {
    fs,
    path,
    frontendRoot,
    stylesDir,
    publicFontsDir: path.resolve(frontendRoot, "public/fonts"),
    publicBrandDir: path.resolve(frontendRoot, "public/brand"),
    indexHtmlPath: path.resolve(frontendRoot, "index.html"),
    tokensCssPath: path.resolve(stylesDir, "tokens.css"),
    appCssPath: path.resolve(stylesDir, "app.css"),
  };
}

function stripCssComments(css: string): string {
  return css.replace(/\/\*[\s\S]*?\*\//g, "");
}

function extractBalancedBlock(source: string, openBraceIndex: number): string {
  let depth = 0;
  for (let i = openBraceIndex; i < source.length; i += 1) {
    const ch = source[i];
    if (ch === "{") {
      depth += 1;
    } else if (ch === "}") {
      depth -= 1;
      if (depth === 0) {
        return source.slice(openBraceIndex + 1, i);
      }
    }
  }
  return "";
}

function findBlockAfterSelector(css: string, selectorPattern: RegExp): string | null {
  const match = selectorPattern.exec(css);
  if (match === null) {
    return null;
  }
  const openIndex = css.indexOf("{", match.index);
  if (openIndex === -1) {
    return null;
  }
  return extractBalancedBlock(css, openIndex);
}

function parseDeclarations(block: string): Map<string, string> {
  const declarations = new Map<string, string>();
  const regex = /(--[a-z0-9-]+|color-scheme)\s*:\s*([^;]+);/gi;
  for (const match of block.matchAll(regex)) {
    const key = match[1]?.trim().toLowerCase();
    const value = match[2]?.trim();
    if (key !== undefined && value !== undefined) {
      declarations.set(key, value);
    }
  }
  return declarations;
}

function resolveCssVar(
  name: string,
  primaryScope: Map<string, string>,
  fallbackScope: Map<string, string> = primaryScope,
  depth = 0,
): string | undefined {
  if (depth > 10) {
    return undefined;
  }
  const raw = primaryScope.get(name) ?? fallbackScope.get(name);
  if (raw === undefined) {
    return undefined;
  }
  const varMatch = /^var\(\s*(--[a-z0-9-]+)\s*\)$/i.exec(raw);
  if (varMatch === null) {
    return raw.toLowerCase();
  }
  const target = varMatch[1]?.toLowerCase();
  if (target === undefined) {
    return raw.toLowerCase();
  }
  return resolveCssVar(target, primaryScope, fallbackScope, depth + 1);
}

function findDisallowedExternalUrls(text: string, allowSvgXmlns = false): string[] {
  const matches = text.match(/(?:https?:)?\/\/[^\s"'`)<>]+/gi) ?? [];
  return matches.filter((url) => {
    if (allowSvgXmlns && url.toLowerCase() === "http://www.w3.org/2000/svg") {
      return false;
    }
    return true;
  });
}

const REQUIRED_SEMANTIC_TOKENS = [
  "--bg",
  "--surface",
  "--surface-alt",
  "--border",
  "--hair",
  "--text",
  "--muted",
  "--faint",
  "--primary",
  "--on-primary",
  "--link",
  "--focus",
  "--mark",
  "--accent-text",
  "--change-bg",
  "--success",
  "--warning",
  "--danger",
  "--info",
  "--nav-active",
  "--sidebar",
  "--shell-bg",
  "--nav-pill-bg",
  "--nav-pill-border",
  "--cta-subtle-bg",
  "--cta-subtle-hover",
  "--cta-subtle-border",
  "--cta-subtle-text",
  "--cta-subtle-icon",
  "--selection-bg",
  "--selection-text",
  "--inset-border",
  "--inset-sheen",
  "--inset-shadow",
  "--canvas-glow",
  "--banner-warn-bg",
  "--banner-danger-bg",
  "--banner-info-bg",
] as const;

const REQUIRED_M0_ALIASES = [
  "--color-bg",
  "--color-surface",
  "--color-surface-subtle",
  "--color-border",
  "--color-border-strong",
  "--color-text",
  "--color-text-muted",
  "--color-status-ok",
  "--color-status-ok-bg",
  "--color-status-warn",
  "--color-status-warn-bg",
  "--color-status-err",
  "--color-status-err-bg",
  "--font-sans",
  "--font-mono",
  "--radius-sm",
  "--radius-md",
  "--radius-pill",
  "--radius-dot",
] as const;

describe("Self-hosted fonts and brand assets", () => {
  it("ships the compressed Google Sans Flex variable woff2 with its OFL text, and zero .ttf files", async () => {
    const { fs, path, publicFontsDir } = await loadTestFs();
    expect(fs.existsSync(publicFontsDir)).toBe(true);

    const fontFiles = [
      "google-sans-flex-400-700.woff2",
    ];

    for (const fileName of fontFiles) {
      const filePath = path.resolve(publicFontsDir, fileName);
      expect(fs.existsSync(filePath), `missing font ${fileName}`).toBe(true);
      const bytes = fs.readFileSync(filePath);
      expect(bytes.byteLength, `font ${fileName} unexpectedly small`).toBeGreaterThan(10_000);
      // WOFF2 header magic bytes: "wOF2"
      expect(Array.from(bytes.slice(0, 4)), `${fileName} is not valid woff2`).toEqual([
        0x77, 0x4f, 0x46, 0x32,
      ]);
    }

    const dirEntries = fs.readdirSync(publicFontsDir);
    expect(
      dirEntries.filter((name) => name.toLowerCase().endsWith(".ttf")),
      "uncompressed .ttf files must not be left in public/fonts",
    ).toEqual([]);

    for (const family of ["Google Sans Flex"]) {
      const slug = family.toLowerCase().replaceAll(" ", "-");
      const oflPath = path.resolve(publicFontsDir, `${slug}-OFL.txt`);
      expect(fs.existsSync(oflPath), `missing licence for ${family}`).toBe(true);
      const oflText = fs.readFileSync(oflPath, "utf8");
      expect(oflText).toMatch(/OFL-1\.1|SIL Open Font License/i);
      expect(oflText).toContain(family);
    }
  });

  it("ships all five Set A brand SVGs with valid viewBox and zero external references", async () => {
    const { fs, path, publicBrandDir } = await loadTestFs();
    expect(fs.existsSync(publicBrandDir)).toBe(true);

    const svgFiles = [
      "logo-light.svg",
      "logo-dark.svg",
      "symbol-light.svg",
      "symbol-dark.svg",
      "favicon.svg",
    ];

    for (const fileName of svgFiles) {
      const filePath = path.resolve(publicBrandDir, fileName);
      expect(fs.existsSync(filePath), `missing brand asset ${fileName}`).toBe(true);
      const content = fs.readFileSync(filePath, "utf8");
      expect(content.trimStart().startsWith("<svg")).toBe(true);
      expect(content).toMatch(/viewBox="[^"]+"/);
      expect(findDisallowedExternalUrls(content, true)).toEqual([]);
    }

    const logoLight = fs.readFileSync(path.resolve(publicBrandDir, "logo-light.svg"), "utf8");
    const logoDark = fs.readFileSync(path.resolve(publicBrandDir, "logo-dark.svg"), "utf8");
    const symbolLight = fs.readFileSync(path.resolve(publicBrandDir, "symbol-light.svg"), "utf8");
    const symbolDark = fs.readFileSync(path.resolve(publicBrandDir, "symbol-dark.svg"), "utf8");

    expect(logoLight).toContain("#1d4b43");
    expect(logoLight).toContain("#171d1c");
    expect(logoDark).toContain("#6da499");
    expect(logoDark).toContain("#f1f4f3");
    expect(symbolLight).toContain("#1d4b43");
    expect(symbolDark).toContain("#6da499");

    // Halftone Sweep mark: the single vermilion echo is kept in every UI variant.
    for (const content of [logoLight, logoDark, symbolLight, symbolDark]) {
      expect(content).toContain("#e0304e");
    }

    // The favicon keeps the echo and lightens its dots for dark browser chrome.
    const favicon = fs.readFileSync(path.resolve(publicBrandDir, "favicon.svg"), "utf8");
    expect(favicon).toContain("#1d4b43");
    expect(favicon).toContain("#e0304e");
    expect(favicon).toMatch(/@media\s*\(prefers-color-scheme:\s*dark\)/);
    expect(favicon).toContain("#6da499");
  });
});

describe("index.html local-only Turkish shell contract", () => {
  it("sets lang='tr', title 'FarenAI', color-scheme 'light dark', local favicon, and zero external URLs", async () => {
    const { fs, indexHtmlPath } = await loadTestFs();
    const html = fs.readFileSync(indexHtmlPath, "utf8");

    expect(html).toMatch(/<html\s+lang="tr"\s*>/i);
    expect(html).toMatch(/<title>\s*FarenAI\s*<\/title>/);
    expect(html).toMatch(
      /<meta\s+name="color-scheme"\s+content="light dark"\s*\/?>/i,
    );
    expect(html).toMatch(
      /<link\s+[^>]*rel="icon"[^>]*href="\/brand\/favicon\.svg"[^>]*\/?>/i,
    );
    expect(html).not.toContain("data:image/svg+xml");
    expect(findDisallowedExternalUrls(html)).toEqual([]);
  });
});

describe("tokens.css Set A dual-theme and accessibility contract", () => {
  it("contains zero external URLs and declares local variable woff2 @font-face rule for Google Sans Flex", async () => {
    const { fs, tokensCssPath } = await loadTestFs();
    const css = stripCssComments(fs.readFileSync(tokensCssPath, "utf8"));

    expect(findDisallowedExternalUrls(css)).toEqual([]);

    for (const [family, min, max] of [
      ["Google Sans Flex", 400, 700],
    ] as const) {
      const pattern = new RegExp(
        `@font-face\\s*\\{[^}]*font-family:\\s*["']${family}["'][^}]*url\\(["']\\/fonts\\/${family.toLowerCase().replaceAll(" ", "-")}-${min}-${max}\\.woff2["']\\)\\s*format\\(["']woff2["']\\)[^}]*font-weight:\\s*${min} ${max}[^}]*\\}`,
        "i",
      );
      expect(css, `missing @font-face for ${family}`).toMatch(pattern);
    }
  });

  it("rounds corners from one small scale, never with a literal", async () => {
    const { fs, tokensCssPath, appCssPath } = await loadTestFs();
    const tokens = stripCssComments(fs.readFileSync(tokensCssPath, "utf8"));
    const root = parseDeclarations(findBlockAfterSelector(tokens, /(?:^|\n)\s*:root\s*\{/) ?? "");
    expect(
      ["--radius-sm", "--radius-md", "--radius-lg", "--radius-pill"].map((name) => root.get(name)),
    ).toEqual(["5px", "8px", "10px", "999px"]);
    const app = stripCssComments(fs.readFileSync(appCssPath, "utf8"));
    const literal = (app.match(/border-radius:[^;]+;/g) ?? []).filter(
      (rule) => !/^border-radius:\s*(?:var\(--radius-[a-z]+\)|0|\s)+;$/.test(rule),
    );
    expect(literal).toEqual([]);
  });

  it("declares all Set A semantic tokens in :root, [data-theme='dark'], and @media (prefers-color-scheme: dark)", async () => {
    const { fs, tokensCssPath } = await loadTestFs();
    const css = stripCssComments(fs.readFileSync(tokensCssPath, "utf8"));

    const rootBlock = findBlockAfterSelector(css, /(?:^|\n)\s*:root\s*\{/);
    expect(rootBlock, "missing :root block").not.toBeNull();

    const dataDarkBlock = findBlockAfterSelector(
      css,
      /(?:^|\n)\s*\[data-theme="dark"\]\s*\{/,
    );
    expect(dataDarkBlock, 'missing [data-theme="dark"] block').not.toBeNull();

    const mediaDarkOuter = findBlockAfterSelector(
      css,
      /@media\s*\(\s*prefers-color-scheme\s*:\s*dark\s*\)\s*\{/,
    );
    expect(mediaDarkOuter, "missing @media (prefers-color-scheme: dark)").not.toBeNull();

    const mediaDarkRoot = findBlockAfterSelector(
      mediaDarkOuter ?? "",
      /:root:not\(\[data-theme="light"\]\)\s*\{/,
    );
    expect(
      mediaDarkRoot,
      'missing :root:not([data-theme="light"]) inside @media (prefers-color-scheme: dark)',
    ).not.toBeNull();

    const lightDecls = parseDeclarations(rootBlock ?? "");
    const dataDarkDecls = parseDeclarations(dataDarkBlock ?? "");
    const mediaDarkDecls = parseDeclarations(mediaDarkRoot ?? "");

    expect(lightDecls.get("color-scheme")).toBe("light");
    expect(dataDarkDecls.get("color-scheme")).toBe("dark");
    expect(mediaDarkDecls.get("color-scheme")).toBe("dark");

    for (const token of REQUIRED_SEMANTIC_TOKENS) {
      expect(lightDecls.has(token), `light :root missing ${token}`).toBe(true);
      expect(dataDarkDecls.has(token), `[data-theme="dark"] missing ${token}`).toBe(true);
      expect(
        mediaDarkDecls.has(token),
        `@media (prefers-color-scheme: dark) missing ${token}`,
      ).toBe(true);
    }

    for (const alias of REQUIRED_M0_ALIASES) {
      expect(lightDecls.has(alias), `M0 alias ${alias} missing in :root`).toBe(true);
      if (alias.startsWith("--color-")) {
        expect(
          lightDecls.get(alias),
          `M0 color alias ${alias} must map via var(...) to Set A semantic tokens`,
        ).toMatch(/^var\(--[a-z0-9-]+\)$/i);
      }
    }
  });

  it("enforces Set A brand guardrails: #e0304e never normal text, danger distinct from accent", async () => {
    const { fs, tokensCssPath } = await loadTestFs();
    const css = stripCssComments(fs.readFileSync(tokensCssPath, "utf8"));

    const rootBlock = findBlockAfterSelector(css, /(?:^|\n)\s*:root\s*\{/) ?? "";
    const dataDarkBlock =
      findBlockAfterSelector(css, /(?:^|\n)\s*\[data-theme="dark"\]\s*\{/) ?? "";
    const mediaDarkOuter =
      findBlockAfterSelector(
        css,
        /@media\s*\(\s*prefers-color-scheme\s*:\s*dark\s*\)\s*\{/,
      ) ?? "";
    const mediaDarkRoot =
      findBlockAfterSelector(mediaDarkOuter, /:root:not\(\[data-theme="light"\]\)\s*\{/) ??
      "";

    const light = parseDeclarations(rootBlock);
    const darkAttr = parseDeclarations(dataDarkBlock);
    const darkMedia = parseDeclarations(mediaDarkRoot);

    // Light theme exact warm broken-white Muted Sage colors
    expect(resolveCssVar("--bg", light)).toBe("#dadcd4");
    expect(resolveCssVar("--surface", light)).toBe("#e2e4dc");
    expect(resolveCssVar("--sidebar", light)).toBe("#c7cbc2");
    expect(resolveCssVar("--primary", light)).toBe("#154038");
    expect(resolveCssVar("--text", light)).toBe("#111817");
    expect(resolveCssVar("--mark", light)).toBe("#e0304e");
    expect(resolveCssVar("--accent-text", light)).toBe("#9e1230");
    expect(resolveCssVar("--danger", light)).toBe("#922d1c");

    // #e0304e MUST NEVER be assigned to normal text tokens
    for (const textToken of [
      "--accent-text",
      "--text",
      "--color-text",
      "--muted",
      "--color-text-muted",
      "--link",
      "--danger",
      "--color-status-err",
    ]) {
      expect(
        resolveCssVar(textToken, light),
        `${textToken} must not resolve to #e0304e in light theme`,
      ).not.toBe("#e0304e");
      expect(
        resolveCssVar(textToken, darkAttr, light),
        `${textToken} must not resolve to #e0304e in [data-theme="dark"]`,
      ).not.toBe("#e0304e");
      expect(
        resolveCssVar(textToken, darkMedia, light),
        `${textToken} must not resolve to #e0304e in dark media theme`,
      ).not.toBe("#e0304e");
    }

    // Dark theme exact Set A colors (identical across [data-theme="dark"] and prefers-color-scheme)
    for (const darkScope of [darkAttr, darkMedia]) {
      expect(resolveCssVar("--bg", darkScope, light)).toBe("#141a19");
      expect(resolveCssVar("--surface", darkScope, light)).toBe("#1b2221");
      expect(resolveCssVar("--primary", darkScope, light)).toBe("#6da499");
      expect(resolveCssVar("--text", darkScope, light)).toBe("#f1f4f3");
      expect(resolveCssVar("--mark", darkScope, light)).toBe("#f8606f");
      expect(resolveCssVar("--accent-text", darkScope, light)).toBe("#f8606f");
      expect(resolveCssVar("--danger", darkScope, light)).toBe("#fe846e");
    }

    // Danger tokens distinct from accent tokens in both themes
    const lightDanger = resolveCssVar("--danger", light);
    const lightAccentText = resolveCssVar("--accent-text", light);
    const lightMark = resolveCssVar("--mark", light);
    expect(lightDanger).toBe("#922d1c");
    expect(lightDanger).not.toBe(lightAccentText);
    expect(lightDanger).not.toBe(lightMark);

    const darkDanger = resolveCssVar("--danger", darkMedia, light);
    const darkAccentText = resolveCssVar("--accent-text", darkMedia, light);
    expect(darkDanger).toBe("#fe846e");
    expect(darkDanger).not.toBe(darkAccentText);
  });

  it("includes tabular-nums, underlined links, :focus-visible ring, and prefers-reduced-motion base rules", async () => {
    const { fs, tokensCssPath } = await loadTestFs();
    const css = stripCssComments(fs.readFileSync(tokensCssPath, "utf8"));

    expect(css).toMatch(/font-variant-numeric\s*:\s*tabular-nums/i);
    expect(css).toMatch(/text-decoration\s*:\s*underline/i);
    expect(css).toMatch(/text-underline-offset\s*:/i);
    expect(css).toMatch(/:focus-visible\s*\{[^}]*var\(--focus\)/i);
    expect(css).toMatch(/@media\s*\(\s*prefers-reduced-motion\s*:\s*reduce\s*\)/i);
  });
});

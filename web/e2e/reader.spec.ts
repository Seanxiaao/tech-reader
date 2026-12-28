import { expect, test, type Page } from "@playwright/test";

const selected = (page: Page) => page.locator(".list li[aria-current] .title");
const reading = (page: Page) => page.locator(".reader header h1");

// Any script error or blocked resource fails the test.
test.beforeEach(({ page }) => {
  page.on("pageerror", (e) => { throw e; });
  page.on("console", (m) => { if (m.type() === "error") throw new Error(m.text()); });
});

test("work through the inbox with the keyboard", async ({ page }) => {
  await page.goto("/?source=alpha");
  await expect(selected(page)).toHaveText("Alpha post 0");
  await page.keyboard.press("j");
  await page.keyboard.press("j");
  await page.keyboard.press("k");
  await expect(selected(page)).toHaveText("Alpha post 1");

  await page.keyboard.press("Enter");
  await expect(reading(page)).toHaveText("Alpha post 1");
  await page.keyboard.press("j");
  await expect(reading(page)).toHaveText("Alpha post 2");
  await page.keyboard.press("e"); // archive: on to the next one
  await expect(reading(page)).toHaveText("Alpha post 3");
  await page.getByRole("button", { name: "撤销" }).click();
  await expect(reading(page)).toHaveText("Alpha post 2");
  await page.keyboard.press("Escape");
  await expect(page.locator(".reader")).toHaveCount(0);
  await expect(selected(page)).toHaveText("Alpha post 2"); // back in its old place
  await page.keyboard.press("k");
  await expect(selected(page)).toHaveText("Alpha post 1");
});

test("filing moves an article between views, and starring keeps it in place", async ({ page }) => {
  await page.goto("/?source=beta");
  await expect(selected(page)).toHaveText("Beta post 0");
  await page.keyboard.press("s");
  await expect(selected(page)).toHaveText("★ Beta post 0");
  await page.keyboard.press("l");
  await expect(selected(page)).toHaveText("Beta post 1");
  await page.keyboard.press("e");
  await expect(page.getByText("今天看完了")).toBeVisible();
  await page.getByRole("button", { name: /^稍后读/ }).click();
  await expect(selected(page)).toHaveText("★ Beta post 0");
  await page.getByRole("button", { name: /^收藏/ }).click();
  await expect(page.locator(".list li")).toHaveCount(1);
  await page.keyboard.press("s"); // unstar: it leaves this view
  await expect(page.locator(".list li")).toHaveCount(0);
});

test("the address keeps the place through reload and back", async ({ page }) => {
  await page.goto("/?source=alpha");
  await page.getByText("Alpha post 5", { exact: true }).click();
  await expect(reading(page)).toHaveText("Alpha post 5");
  await page.reload();
  await expect(reading(page)).toHaveText("Alpha post 5");
  await page.keyboard.press("j");
  await expect(reading(page)).toHaveText("Alpha post 6");
  await page.goBack();
  await expect(page.locator(".reader")).toHaveCount(0);
});

test("more items load on the way down", async ({ page }) => {
  await page.goto("/?source=alpha");
  await expect(page.locator(".list li")).toHaveCount(50);
  for (let i = 0; i < 47; i++) await page.keyboard.press("j");
  await expect(page.locator(".list li")).toHaveCount(60);
});

test("math, lists and images are shown, and text still matches the server", async ({ page }) => {
  await page.goto("/?source=alpha");
  await expect(selected(page)).toHaveText("Alpha post 0");
  await page.keyboard.press("Enter");
  const content = page.locator(".reader .content");
  await expect(content.locator(".katex").first()).toBeVisible();
  await expect(content.locator('[data-math="display"] .katex-display')).toHaveCount(1);
  await expect(content.locator('li[data-list="ol"]').first()).toHaveAttribute("data-n", "3");
  const img = content.locator("img");
  await img.scrollIntoViewIfNeeded();
  await expect(img).toHaveAttribute("src", /^\/api\/images\//);
  await expect.poll(() => img.evaluate((i: HTMLImageElement) => i.naturalWidth)).toBe(300);

  // Highlight offsets depend on this: the text of every block, math as LaTeX, hashes to its id.
  const wrong = await content.evaluate(async (root) => {
    const bad: string[] = [];
    for (const el of root.querySelectorAll<HTMLElement>("[data-pid]")) {
      const copy = el.cloneNode(true) as HTMLElement;
      for (const m of copy.querySelectorAll<HTMLElement>("[data-tex]")) m.textContent = m.dataset.tex!;
      const text = copy.textContent!.replace(/\s+/g, " ");
      const hash = new Uint8Array(await crypto.subtle.digest("SHA-1", new TextEncoder().encode(text)));
      const hex = [...hash.slice(0, 4)].map((b) => b.toString(16).padStart(2, "0")).join("");
      if (!el.dataset.pid!.endsWith(hex)) bad.push(text);
    }
    return bad;
  });
  expect(wrong).toEqual([]);
});

test("shortcuts leave typing and browser keys alone", async ({ page }) => {
  await page.goto("/?source=alpha");
  await expect(selected(page)).toHaveText("Alpha post 0");
  await page.getByLabel("语言").focus();
  await page.keyboard.press("j");
  await expect(selected(page)).toHaveText("Alpha post 0");
});

/** Select from the start of one text to the end of another, as a drag would. */
async function select(page: Page, block: string, from: string, to: string) {
  await page.evaluate(([block, from, to]) => {
    const walk = document.createTreeWalker(document.querySelector(".content")!, NodeFilter.SHOW_TEXT);
    const first = [...document.querySelectorAll(".content > *")].find((b) => b.textContent!.startsWith(block!))!;
    walk.currentNode = first;
    const find = (needle: string) => {
      do {
        const at = walk.currentNode instanceof Text ? walk.currentNode.data.indexOf(needle) : -1;
        if (at >= 0) return [walk.currentNode, at] as const;
      } while (walk.nextNode());
      throw new Error(`not on the page: ${needle}`);
    };
    const [a, start] = find(from!);
    const [b, end] = find(to!);
    getSelection()!.setBaseAndExtent(a, start, b, end + to!.length);
  }, [block, from, to]);
}

async function open(page: Page, title: string) {
  await page.goto("/?source=alpha");
  await page.getByText(title, { exact: true }).click();
  await expect(reading(page)).toHaveText(title);
}

test("highlight, write a note, find it again, delete it", async ({ page }) => {
  await open(page, "Alpha post 0");
  await select(page, "Energy", "Energy", "Raft"); // across a formula, an emoji and into a link
  await page.getByRole("button", { name: /^写笔记/ }).click();
  await page.getByLabel("笔记", { exact: true }).fill("jkl 与质能方程比较"); // j, k and l are typed, not shortcuts
  await page.getByLabel("笔记", { exact: true }).press("ControlOrMeta+Enter");
  const notes = page.getByRole("complementary", { name: "高亮和笔记" });
  await expect(notes.locator("q")).toHaveText("Energy is E = mc^2 here \u{1F600}, and see Raft");
  await expect(notes).toContainText("jkl 与质能方程比较");

  await page.reload();
  const marks = page.locator(".content mark");
  await expect(marks.first()).toHaveText("Energy is ");
  await expect(marks.last()).toHaveText("Raft");
  await expect(marks.locator(".katex")).toHaveCount(1);

  await page.keyboard.press("Escape");
  await page.keyboard.press("/");
  await page.keyboard.type("质能");
  await page.locator(".marks button").click();
  await expect(marks.first()).toBeInViewport();

  await marks.first().click();
  await page.getByRole("button", { name: "删除高亮" }).click();
  await expect(marks).toHaveCount(0);
  await expect(notes).toHaveCount(0);
  await page.reload();
  await expect(reading(page)).toBeVisible();
  await expect(marks).toHaveCount(0);
});

test("a selection over several paragraphs becomes one highlight in each", async ({ page }) => {
  await open(page, "Alpha post 0");
  await select(page, "fourth", "fourth", "nested");
  await page.keyboard.press("h");
  await expect(page.locator(".content mark")).toHaveText(["fourth", "nested"]);
  await select(page, "def elect", "elect", "return"); // inside coloured code, keeping the line break
  await page.keyboard.press("h");
  await expect(page.getByRole("complementary", { name: "高亮和笔记" }).locator("q")).toHaveText(
    ["elect(term):\n    return", "fourth", "nested"]);
});

test("reading to the end files the article as read", async ({ page }) => {
  await page.clock.install();
  await open(page, "Alpha post 20");
  const pane = page.locator(".reader");
  for (let i = 0; i < 4; i++) {
    await pane.press("ArrowDown"); // still there
    await page.clock.runFor(30_000);
  }
  await page.keyboard.press("Escape");
  await expect(page.locator(".list li", { hasText: "Alpha post 20" })).toContainText(/读到 \d+%/); // not at the end yet

  await page.getByText("Alpha post 20", { exact: true }).click();
  await expect(reading(page)).toHaveText("Alpha post 20");
  await pane.evaluate((p) => p.scrollTo(0, p.scrollHeight));
  await page.clock.runFor(2_000);
  await page.keyboard.press("Escape");
  await expect(page.locator(".list li", { hasText: "Alpha post 20" })).toHaveCount(0);
  await expect(selected(page)).toHaveText("Alpha post 21"); // not back to the top
  await page.getByRole("button", { name: /^已读/ }).click();
  await expect(page.locator(".list li")).toHaveCount(1);
});

test("time away from the keyboard does not count as reading", async ({ page }) => {
  await page.clock.install();
  await open(page, "Alpha post 30");
  await page.locator(".reader").evaluate((p) => new Promise<void>((done) => {
    p.addEventListener("scroll", () => done(), { once: true }); // or it lands in the middle of the fast-forward
    p.scrollTo(0, p.scrollHeight);
  }));
  const sent: number[] = [];
  page.on("request", (r) => {
    if (!r.url().endsWith("/api/events")) return;
    expect(r.postDataJSON().device).toMatch(/^(mac|windows|other)$/);
    for (const e of r.postDataJSON().events) if (e.type === "read_tick") sent.push(e.value.active_ms);
  });
  await page.clock.runFor(600_000);
  await page.keyboard.press("Escape");
  const total = () => sent.reduce((a, b) => a + b, 0);
  await expect.poll(total).toBeGreaterThan(50_000); // the last batches arrive after the page is left
  await page.waitForLoadState("networkidle");
  expect(total()).toBeLessThan(70_000);
});

test("search as you type", async ({ page }) => {
  await page.goto("/");
  await page.keyboard.press("/");
  await page.keyboard.type("alpha post 4");
  await expect(page.locator(".list li").first()).toContainText("Alpha post 4");
  await page.keyboard.press("Enter");
  await page.keyboard.press("Enter");
  await expect(reading(page)).toContainText("Alpha post 4");
  await page.keyboard.press("Escape");
  await expect(page.getByLabel("搜索")).toHaveValue("alpha post 4");
  await page.keyboard.press("Escape");
  await expect(page.locator(".list li")).toHaveCount(50);
  await page.getByLabel("搜索").fill("nosuchword");
  await expect(page.getByText("没有找到“nosuchword”")).toBeVisible();
});

test("on a phone the article gets the whole screen", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 780 });
  await open(page, "Alpha post 0");
  expect((await page.locator(".reader").boundingBox())?.height).toBe(780);
  await page.getByRole("button", { name: "← 返回" }).click();
  await expect(page.getByLabel("搜索")).toBeVisible();
});

test("import an article", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "+ 导入文章" }).click();
  const field = page.getByLabel("网址或 arXiv ID");
  await field.fill("not an address");
  await field.press("Enter");
  await expect(page.getByRole("dialog")).toContainText("请输入网址");
  await field.fill("extra.test/new");
  await field.press("Enter");
  await expect(reading(page)).toHaveText("Imported by hand");
  await page.keyboard.press("Escape");
  await expect(page.getByRole("button", { name: /^稍后读/ })).toHaveAttribute("aria-current", "true");
  await expect(page.locator(".list li", { hasText: "Imported by hand" })).toHaveCount(1);
});

test("ask about a passage, ask more, find it again, delete it", async ({ page }) => {
  await page.goto("/?source=alpha");
  await page.getByText("Alpha post 7", { exact: true }).click();
  await page.locator(".content p").first().dblclick({ position: { x: 20, y: 12 } });
  await page.getByRole("button", { name: /^问 AI/ }).click();
  const panel = page.getByRole("complementary", { name: "问 AI" });
  await panel.getByRole("button", { name: "这里为什么这么说？" }).click();
  await expect(panel.locator(".answer")).toContainText("你问的是：这里为什么这么说？");
  await expect(panel.locator(".answer strong")).toHaveText("Raft");
  await expect(panel.locator(".answer img")).toHaveCount(0); // an answer is text, never HTML

  const box = panel.getByRole("textbox", { name: "问题" });
  await box.fill("fail");
  await box.press("Enter");
  await expect(panel.getByRole("alert")).toContainText("额度用完了");
  await expect(box).toHaveValue("fail");
  await box.fill("再说说");
  await box.press("Enter");
  await expect(panel.locator(".answer")).toHaveCount(2);
  await expect(panel.locator(".answer").last()).toContainText("你问的是：再说说");
  await box.press("Escape");
  await expect(panel).toHaveCount(0);
  await expect(reading(page)).toHaveText("Alpha post 7"); // Esc closed only the panel

  await page.reload();
  await page.locator(".notes").getByRole("button", { name: /这里为什么这么说/ }).click();
  await expect(panel.locator(".answer")).toHaveCount(2);
  await panel.getByRole("button", { name: "删除" }).click();
  await expect(page.locator(".notes")).toHaveCount(0);
});

test("on a phone the questions open from the bottom", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 800 });
  await page.goto("/?source=alpha");
  await page.getByText("Alpha post 8", { exact: true }).click();
  await page.locator(".content p").first().dblclick({ position: { x: 20, y: 12 } });
  await page.getByRole("button", { name: /^问 AI/ }).click();
  const box = (await page.getByRole("complementary", { name: "问 AI" }).boundingBox())!;
  expect(box.width).toBe(390);
  expect(box.y).toBeGreaterThan(150); // the passage's surroundings stay visible
});

/** What is at the top of the article's visible part. */
const atTop = (page: Page) => page.locator(".reader").evaluate((pane) => {
  const top = pane.getBoundingClientRect().top + 60;
  const block = [...pane.querySelectorAll<HTMLElement>(".content > [data-pid]")].findLast((b) => b.getBoundingClientRect().top <= top);
  return block?.dataset.pid;
});

test("an article opens where it was left", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 500 });
  await page.goto("/?source=alpha");
  await page.getByText("Alpha post 0", { exact: true }).click();
  await expect(reading(page)).toHaveText("Alpha post 0");
  await page.locator(".reader").evaluate((pane) => pane.scrollTo(0, 1500));
  await expect.poll(() => page.evaluate(() => Object.keys(JSON.parse(localStorage.getItem("spots") ?? "{}")).length)).toBe(1);
  const left = await atTop(page);
  expect(left).toBeTruthy();
  await page.getByRole("button", { name: "← 返回" }).click();
  await page.getByText("Alpha post 0", { exact: true }).click();
  await expect.poll(() => atTop(page)).toBe(left);
  await page.reload();
  await expect.poll(() => atTop(page)).toBe(left);

  await page.locator(".reader").evaluate((pane) => pane.scrollTo(0, 0)); // left at its start: nothing to remember
  await expect.poll(() => page.evaluate(() => localStorage.getItem("spots"))).toBe("{}");
});

test("the installed app starts with the article that was open", async ({ page }) => {
  await page.addInitScript(() => Object.defineProperty(navigator, "standalone", { value: true })); // as on iOS
  await page.goto("/");
  await expect(page.locator(".reader")).toHaveCount(0);
  await page.goto("/?source=alpha");
  await page.getByText("Alpha post 11", { exact: true }).click();
  await expect(reading(page)).toHaveText("Alpha post 11");
  await page.goto("/"); // iOS stopped the app; it starts again
  await expect(reading(page)).toHaveText("Alpha post 11");
  await page.goBack();
  await expect(page.locator(".reader")).toHaveCount(0);
  await expect(page).toHaveURL(/source=alpha/);
  await page.goto("/");
  await expect(page.locator(".list li").first()).toBeVisible();
  await expect(page.locator(".reader")).toHaveCount(0); // it was left at the list
});

test("it can be installed", async ({ page, request }) => {
  await page.goto("/");
  const manifest = await (await request.get("/manifest.json")).json();
  for (const { src, sizes } of [...manifest.icons, { src: "/icon-180.png", sizes: "180x180" }]) {
    const size = await page.evaluate(async (src) => {
      const img = new Image();
      img.src = src;
      await img.decode();
      return `${img.naturalWidth}x${img.naturalHeight}`;
    }, src);
    expect(size).toBe(sizes);
  }
  const chrome = await page.context().newCDPSession(page);
  const { installabilityErrors } = await chrome.send("Page.getInstallabilityErrors");
  expect(installabilityErrors.map((e) => e.errorId).filter((id) => id !== "in-incognito")).toEqual([]);
});

test("Chinese below the English, on and off", async ({ page }) => {
  await page.goto("/?source=alpha");
  await page.getByText("Alpha post 0", { exact: true }).click();
  const content = page.locator(".reader .content");
  const english = await content.locator("> [data-pid]").evaluateAll((all) => all.map((b) => b.textContent));
  await page.getByRole("button", { name: "中英对照" }).click();
  await expect(page.getByRole("button", { name: "翻译中…" })).toBeVisible();
  await expect(page.getByRole("button", { name: "只看英文" })).toBeVisible(); // finished
  const pairs = await content.locator("> .zh").evaluateAll((all) => all.map((z) => {
    const above = z.previousElementSibling as HTMLElement;
    return { same: above.tagName === z.tagName || above.tagName === "FIGURE", pid: !!above.dataset.pid, text: z.textContent!.startsWith("译：") };
  }));
  expect(pairs.length).toBeGreaterThan(12);
  expect(pairs.every((p) => p.same && p.pid && p.text)).toBe(true);
  await expect(content.locator("> p.zh .katex")).toHaveCount(1); // the formula, drawn again
  await expect(content.locator('> p.zh a[href="https://alpha.test/raft"][target="_blank"]')).toHaveText("Raft");
  await expect(content.locator("> pre + .zh")).toHaveCount(0);
  const x = (sel: string) => content.locator(sel).first().evaluate((e) => e.getBoundingClientRect().left);
  expect(await x('> li.zh[data-level="2"]')).toBe(await x('> li[data-pid][data-level="2"]'));

  // Highlights still belong to the English.
  const marks = content.locator("> h2[data-pid] mark"); // other tests mark paragraphs of this article
  await content.locator("> h2[data-pid]").first().dblclick({ position: { x: 20, y: 12 } });
  await page.keyboard.press("h");
  await expect(marks).toHaveCount(1);
  await marks.click();
  await page.getByRole("button", { name: "删除高亮" }).click();
  await expect(marks).toHaveCount(0);

  // Switching keeps the place, and the choice and the translation survive a reload.
  await page.locator(".reader").evaluate((pane) => pane.scrollTo(0, 1200));
  const top = () => page.locator(".reader").evaluate((pane) => {
    const block = [...pane.querySelectorAll<HTMLElement>(".content > [data-pid]")].find((e) => e.getBoundingClientRect().bottom > pane.getBoundingClientRect().top + 60)!;
    return { pid: block.dataset.pid, y: Math.round(block.getBoundingClientRect().top) };
  });
  const y = (pid?: string) => content.locator(`> [data-pid="${pid}"]`).evaluate((e) => Math.round(e.getBoundingClientRect().top));
  let reading = await top();
  await page.keyboard.press("t");
  await expect(content.locator("> .zh")).toHaveCount(0);
  expect(await y(reading.pid)).toBe(reading.y);
  expect(await content.locator("> [data-pid]").evaluateAll((all) => all.map((b) => b.textContent))).toEqual(english);
  reading = await top();
  await page.keyboard.press("t");
  await expect(content.locator("> .zh")).toHaveCount(pairs.length);
  expect(await y(reading.pid)).toBe(reading.y);
  let asked = 0;
  page.on("request", (r) => { if (r.url().endsWith("/translate")) asked++; });
  await page.reload();
  await expect(content.locator("> .zh")).toHaveCount(pairs.length);
  expect(asked).toBe(0);
});

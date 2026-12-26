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

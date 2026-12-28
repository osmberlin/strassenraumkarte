import { expect, test } from '@playwright/test'

/** The example pages draw all their maps without an error. Requires `bun run dev`. */
for (const file of ['features.html', 'stamen.html']) {
  test(`${file} has no console errors`, async ({ page }) => {
    const errors: string[] = []
    page.on('console', (m) => m.type() === 'error' && !m.text().includes('Failed to load resource') && errors.push(m.text()))
    page.on('pageerror', (e) => errors.push(e.message))
    await page.goto(`/${file}`)
    const cards = page.locator('section[id]')
    await expect(cards).not.toHaveCount(0)
    for (const card of await cards.all()) {
      await card.scrollIntoViewIfNeeded()
      await expect(card.locator('canvas')).toHaveCount(await card.locator('.map').count())
    }
    await page.waitForTimeout(3000)
    expect(errors).toEqual([])
  })
}

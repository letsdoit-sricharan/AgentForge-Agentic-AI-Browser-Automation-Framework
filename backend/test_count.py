import asyncio
from playwright.async_api import async_playwright

async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=False)
        context = await browser.new_context()
        page = await context.new_page()
        
        await page.goto('https://in.bookmyshow.com', timeout=60000)
        await page.locator('input[placeholder="Search for your city"]').wait_for(timeout=15000)
        await page.locator('input[placeholder="Search for your city"]').fill("Mumbai")
        await page.locator('li:has-text("Mumbai")').first.click(force=True)
        await page.wait_for_timeout(5000)
        
        count = await page.locator('div[aria-label*="Search for Movies"]').count()
        print(f"Count of div[aria-label]: {count}")
        
        count_span = await page.locator('span:has-text("Search for Movies")').count()
        print(f"Count of span: {count_span}")
        
        html = await page.evaluate('''() => {
            let els = document.querySelectorAll('div[aria-label*="Search for Movies"]');
            let res = [];
            els.forEach((el, i) => {
                let rect = el.getBoundingClientRect();
                res.push(`Element ${i}: ${rect.width}x${rect.height} at ${rect.left},${rect.top}. HTML: ${el.outerHTML}`);
            });
            return res.join('\\n');
        }''')
        print("Details:")
        print(html)
            
        await browser.close()

if __name__ == "__main__":
    asyncio.run(main())

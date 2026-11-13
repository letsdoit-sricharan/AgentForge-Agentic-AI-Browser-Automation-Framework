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
        
        # Click the search bar
        await page.locator('div[aria-label*="Search for Movies"]').first.click(force=True)
        await page.wait_for_timeout(2000)
        
        html = await page.evaluate('''() => {
            let els = document.querySelectorAll('[placeholder], [contenteditable="true"], input, textarea');
            let res = [];
            els.forEach(el => res.push(el.outerHTML));
            return res.join('\\n\\n');
        }''')
        
        print("Elements found:")
        print(html)
        
        # Also just dump all text on the page to see if there's a modal
        text = await page.evaluate('() => document.body.innerText.substring(0, 500)')
        print("Text dump:")
        print(text)
        
        await browser.close()

if __name__ == "__main__":
    asyncio.run(main())

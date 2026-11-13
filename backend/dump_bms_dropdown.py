import asyncio
from playwright.async_api import async_playwright

async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=False)
        page = await browser.new_page()
        
        await page.goto('https://in.bookmyshow.com/explore/home/mumbai')
        
        try:
            await page.locator('div[aria-label*="Search for Movies"]').click(force=True, timeout=5000)
        except Exception:
            await page.locator('span:has-text("Search for Movies")').click(force=True, timeout=5000)
            
        await page.locator('input[placeholder*="Search for"]').fill("Odyssey")
        await page.wait_for_timeout(3000)
        
        html = await page.evaluate('''() => {
            let el = Array.from(document.querySelectorAll('div, span, a, li')).find(e => e.innerText && e.innerText.includes('The Odyssey') && e.innerText.includes('In cinemas'));
            if (el) {
                return el.outerHTML;
            }
            let input = document.querySelector('input[placeholder*="Search for"]');
            if (input) {
                let modal = input.closest('div[role="dialog"]') || input.parentElement.parentElement.parentElement.parentElement;
                if (modal) return modal.innerHTML.substring(0, 5000);
            }
            return "NOT FOUND";
        }''')
        
        print("HTML DUMP:")
        print(html)
        
        await browser.close()

if __name__ == "__main__":
    asyncio.run(main())

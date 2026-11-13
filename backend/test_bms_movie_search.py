import asyncio
from playwright.async_api import async_playwright

async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/114.0.0.0 Safari/537.36"
        )
        page = await context.new_page()
        await page.goto("https://in.bookmyshow.com/explore/home/mumbai", wait_until="load")
        
        try:
            print("Page loaded. Looking for Search button...")
            search_btn = page.locator('div[aria-label*="Search for Movies"]').first
            await search_btn.click(force=True)
            await page.wait_for_timeout(1000)
            
            print("Looking for search input...")
            search_input = page.locator('input[placeholder*="Search for"]').first
            
            print("Typing 'The Odyssey'...")
            await search_input.fill("The Odyssey")
            await page.wait_for_timeout(2000)
            
            print("Dumping search results HTML...")
            results_html = await page.evaluate('''() => {
                const el = document.querySelector('input[placeholder*="Search for"]');
                if(el) {
                    let parent = el.parentElement;
                    for(let i=0; i<6; i++) {
                        if(parent && parent.parentElement) parent = parent.parentElement;
                    }
                    return parent ? parent.innerHTML : 'No parent';
                }
                return 'No input found';
            }''')
            
            with open("search_results_dump.html", "w", encoding="utf-8") as f:
                f.write(results_html)
            print("Dumped search results HTML to search_results_dump.html")
            
            # Now click it
            print("Clicking the suggestion...")
            # We will use XPath to find a div whose exact string value is 'The Odyssey' or just contains it
            suggestion = page.locator('xpath=//div[span[contains(text(), "Odyssey")]]').first
            
            # Alternative: get by exact text if it works
            # suggestion = page.get_by_text("The Odyssey", exact=True)
            
            if await suggestion.is_visible():
                await suggestion.click(force=True)
                print("Clicked suggestion!")
            else:
                print("Suggestion not visible!")
                
            await page.wait_for_timeout(3000)
            print("Current URL:", page.url)
            print("Title:", await page.title())
            
        except Exception as e:
            print("Error:", e)
        finally:
            await browser.close()

if __name__ == "__main__":
    asyncio.run(main())

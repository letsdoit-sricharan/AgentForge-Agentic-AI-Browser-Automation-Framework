const { chromium } = require('playwright');

(async () => {
  const browser = await chromium.launch({ headless: false });
  const page = await browser.newPage();
  
  await page.goto('https://in.bookmyshow.com/explore/home/mumbai');
  
  // click search button
  await page.locator('div[aria-label*="Search for Movies"]').click({ force: true }).catch(() => {});
  try {
     await page.locator('span:has-text("Search for Movies")').click({ force: true }).catch(() => {});
  } catch(e) {}
  
  // Wait for input
  await page.waitForSelector('input[placeholder*="Search for"]', { timeout: 10000 });
  await page.fill('input[placeholder*="Search for"]', 'Odyssey');
  
  // Wait a bit
  await page.waitForTimeout(3000);
  
  // Evaluate and get HTML
  const html = await page.evaluate(() => {
     let el = Array.from(document.querySelectorAll('div, span, a, li')).find(e => e.innerText && e.innerText.includes('The Odyssey') && e.innerText.includes('In cinemas'));
     if (el) {
        return el.outerHTML;
     }
     
     // just dump the modal innerHTML
     let input = document.querySelector('input[placeholder*="Search for"]');
     if (input) {
         let modal = input.closest('div[role="dialog"]') || input.parentElement.parentElement.parentElement.parentElement;
         if (modal) return modal.innerHTML.substring(0, 5000);
     }
     return "NOT FOUND";
  });
  
  console.log("HTML DUMP:");
  console.log(html);
  
  await browser.close();
})();

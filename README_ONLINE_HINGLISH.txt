BUSINESS DATA SCRAPER — ONLINE DEPLOYMENT PACKAGE

IMPORTANT:
Yeh package online hosting ke liye ready hai, lekin abhi public website URL nahi bana hai.
Public URL banane ke liye aapko apne GitHub aur Render account se deploy karna hoga.
Main aapke account mein login karke hosting activate nahi kar sakta.

SABSE AASAN TARIKA (Render):
1. ZIP ko Extract karein.
2. github.com par login/create account karein.
3. New repository banayein: business-data-scraper
4. Is extracted folder ki saari files GitHub repository mein upload karein.
5. render.com par GitHub se sign in karein.
6. New + > Blueprint choose karein.
7. business-data-scraper repository select karein.
8. Render render.yaml ko read karke service deploy karega.
9. Deploy complete hone par Render ek public URL dega. Us URL ko mobile/laptop ke browser mein khol sakte hain.

COST / LIMITATIONS:
- Render free plan ki availability/limits badal sakti hain; free service sleep ya resource limits ho sakti hain.
- Public URL ka matlab hai koi bhi jiske paas link hai app khol sakta hai. Is prototype mein login/password nahi hai. Isliye sensitive/private use ke liye public deploy na karein.
- Jobs aur results server memory mein rehte hain; restart/sleep/deploy ke baad delete ho sakte hain. Har search ke baad CSV/Excel download kar lein.
- Ek hi server process/worker configured hai taaki running search status same process mein rahe.
- OSM coverage ke hisaab se results milenge; 500/1000 target guarantee nahi hai.
- Google Maps/Search scrape nahi hota. Source OpenStreetMap hai.
- Website scan robots.txt restrictions follow karta hai; kuch sites skip ho sakti hain.

LOCAL USE:
App.py ko local browser version ki tarah chalane ke liye Python + dependencies chahiye. Online deployment ke liye Render blueprint use karein.

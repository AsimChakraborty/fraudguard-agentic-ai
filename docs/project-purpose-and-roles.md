# FraudGuard: Project Purpose and Roles

## Project-এর উদ্দেশ্য

FraudGuard কার্ড transaction-এ সম্ভাব্য fraud শনাক্ত করে এবং ঝুঁকিপূর্ণ transaction তদন্তের জন্য case তৈরি করে। এর লক্ষ্য হলো investigator-কে দ্রুত প্রাসঙ্গিক তথ্য ও policy reference-সহ একটি report দেওয়া, যাতে তিনি সিদ্ধান্ত নিতে পারেন। চূড়ান্ত সিদ্ধান্ত মানুষ investigator নেন; AI নিজে fraud নিশ্চিত করে না।

## কেন ব্যবহার করবেন

- Transaction জমা দিয়ে fraud risk score ও risk category পাওয়া যায়।
- বেশি ঝুঁকির transaction স্বয়ংক্রিয়ভাবে investigation queue-তে পাঠানো যায়।
- Investigation agent transaction ও customer তথ্য সংগ্রহ করে এবং Qdrant-এ রাখা policy খুঁজে report তৈরি করে।
- Investigator report পর্যালোচনা করে case-এর final outcome নথিভুক্ত করতে পারেন।
- Audit trail-এ transaction, scoring, investigation এবং review-এর গুরুত্বপূর্ণ কাজ রেকর্ড থাকে।

## User role ও অনুমতি

| Role | কী করতে পারে |
|---|---|
| **Auditor** | Transaction, case ও report দেখতে পারে। Read-only; review বা final outcome দিতে পারে না। |
| **Investigator** | Transaction, case ও report দেখতে পারে এবং case-এর final review/outcome দিতে পারে। |
| **Admin** | Transaction submit ও পড়তে পারে; case ও report দেখতে পারে। |
| **API client** | Transaction submit করতে পারে এবং transaction ও prediction পড়তে পারে। |

প্রতিটি role-এর কাজ signed JWT token দিয়ে নিয়ন্ত্রিত হয়। অনুমতি না থাকলে API `403` দেয়; token অনুপস্থিত বা invalid হলে `401` দেয়।

## Model-গুলোর কাজ

- **LightGBM** প্রথমে transaction score করে এবং configured threshold অনুযায়ী `normal`, `monitoring` বা `investigation` category দেয়।
- **Groq-এর Llama LLM** investigation case-এর evidence ও retrieved policy reference ব্যবহার করে structured report তৈরি করতে সাহায্য করে।
- **Human investigator** report দেখে final decision নেন।

## সীমাবদ্ধতা

বর্তমান LightGBM model-এর আসল training features API-তে সরাসরি পাওয়া যায় না। Project তাই synthetic substitute features ব্যবহার করে; threshold-গুলিও placeholder। এই সংস্করণ demo, portfolio এবং workflow পরীক্ষা করার জন্য। বাস্তব payment বা fraud সিদ্ধান্তে ব্যবহারের আগে উপযুক্ত real-world data দিয়ে feature mapping, model এবং threshold validate করতে হবে। Project-এর data synthetic—বাস্তব customer, card বা payment data ব্যবহার করবেন না।

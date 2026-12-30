# خلفيات D5Ui

خلفيات صور وفيديو لمعرض تطبيق D5Ui. هذا المستودع **للوسائط فقط**: لا يحتوي شيفرة التطبيق ولا ملفات تثبيت ولا أسراراً، ولا صوراً مصغّرة (التطبيق يستخرج أول إطار بنفسه).

## إضافة خلفية
1. ادخل مجلد التصنيف (مثل `space/`)، واضغط **Add file → Upload files**.
2. ارفع الملف، ثم **Commit changes**. الرفع من المتصفح حدّه **25 MB** للملف (حدّ GitHub)؛ الأكبر منه يُرفع بأداة `git` من الحاسوب.
3. خلال دقيقة تقريباً يحدّث GitHub ملف `catalog.json`، وتظهر الخلفية في التطبيق عند فتح المعرض أو الضغط على «تحديث».

إذا بقي تشغيل **Actions** معلّقاً (`Queued`) ولم يتحدث الفهرس، حدّثه من الحاسوب (يحتاج `python3` و`ffmpeg`):
```bash
git pull && python3 scripts/build_catalog.py . && git add catalog.json && git commit -m "Update catalog" && git push
```

## إضافة تصنيف جديد
أنشئ مجلداً جديداً باسم إنجليزي صغير (مثل `cars`) وارفع فيه ملفاً واحداً على الأقل. يظهر التصنيف وحده في التطبيق **دون أي تحديث للتطبيق**.
لاسمه بالعربي أضف سطراً في `categories.json`:
```json
"cars": { "ar": "سيارات", "en": "Cars", "order": 15 }
```
وعنوان خلفية بالعربي (اختياري) في `titles.json`.

## شروط الملفات
| | الصور | الفيديو |
|---|---|---|
| الصيغة | jpg, png, webp | mp4 بترميز H.264 (4:2:0) |
| أقصى أبعاد | 4096 | 1920×1080 |
| أقصى حجم | 15 MB | 50 MB |
| الاسم | حروف إنجليزية وأرقام و`- _ .` بلا مسافات | نفسه |

المستحسن للفيديو: 1080p، 30 إطاراً، بلا صوت، مع البدء السريع:
```bash
ffmpeg -i input.mp4 -an -vf "scale='min(1920,iw)':-2,fps=30" -c:v libx264 -profile:v main -crf 23 -pix_fmt yuv420p -movflags +faststart D5Ui-My-Wallpaper.mp4
```
الملف المخالف لا يدخل الفهرس، ويظهر سبب رفضه في تبويب **Actions**، ويبقى الفهرس صالحاً.

## الحقوق
لا ترفع إلا ما تملك حق توزيعه. المستودع عام: كل ملف فيه يستطيع أي شخص تنزيله.
العينات الحالية مولّدة برمجياً خصيصاً لهذا المشروع.

---

**English:** image and video wallpapers for the D5Ui launcher gallery. Media only. Upload into a category folder; a workflow rebuilds `catalog.json`. No thumbnails are stored: the app draws the first frame itself.

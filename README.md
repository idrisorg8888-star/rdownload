# RDownload — កម្មវិធីដោនឡូដលីងផ្ទាល់ខ្លួន

កម្មវិធីវេបស្អាត ងាយស្រួលប្រើ **គ្មានពាណិជ្ជកម្ម និងគ្មានការតាមដាន** សម្រាប់បិទភ្ជាប់លីង ទាញយកវីដេអូ សំឡេង (MP3/M4A) ឬឯកសារផ្ទាល់ (PDF, ZIP, MP4, រូបភាព ។ល។)។

## លក្ខណៈពិសេស
- **ផ្ទាំងប្រើប្រាស់ភាសាខ្មែរស្អាត** គាំទ្រទាំងទូរស័ព្ទ និងកុំព្យូទ័រ (Light / Dark Mode)
- **បិទភ្ជាប់លីងរហ័ស (Paste)** រួមជាមួយការបង្ហាញ Thumbnail ចំណងជើង និងទំហំឯកសារ
- **ជម្រើសគុណភាពច្រើន:** MP4 (360p – 4K), MP3 (128k / 192k / 320k), M4A, និងលីងឯកសារផ្ទាល់
- **របារភាគរយទាញយកផ្ទាល់ (Live Progress)** អាចបោះបង់បានគ្រប់ពេល
- **ទាញយកលីងច្រើន (Batch Mode)** បិទភ្ជាប់ច្រើនលីងម្តងមួយជួរ
- **ប្រវត្តិទាញយកឯកជន** រក្សាទុកតែក្នុង Browser របស់អ្នក (`localStorage`)

## របៀបដំណើរការលើកុំព្យូទ័រផ្ទាល់ខ្លួន

### macOS / Linux
```bash
chmod +x start.sh
./start.sh
```
បន្ទាប់មកបើក `http://localhost:8080` ក្នុង Browser ។

### Windows
ចុចពីរដងលើឯកសារ `start.bat` ឬដំណើរការក្នុង Terminal:
```bat
start.bat
```

### ដំឡើង ffmpeg (សម្រាប់ MP3 និងបញ្ចូលវីដេអូ Full HD 1080p+)
- **Ubuntu/Debian:** `sudo apt install ffmpeg`
- **macOS:** `brew install ffmpeg`
- **Windows:** `winget install Gyan.FFmpeg`

### ធ្វើបច្ចុប្បន្នភាព `yt-dlp` ពេលបណ្តាញសង្គមផ្លាស់ប្តូរប្រព័ន្ធ
```bash
./.venv/bin/pip install --upgrade yt-dlp
```

## បង្ហោះអនឡាញឥតគិតថ្លៃ (Render.com — \$0)

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/idrisorg8888-star/rdownload)

ចុចប៊ូតុងខាងលើ រួចជ្រើសគម្រោង **Free** (`render.yaml` បានកំណត់ Docker + តំបន់ Singapore រួចស្រាប់)។

## របៀបបង្ហោះអនឡាញ (Docker)
```bash
docker build -t rdownload .
docker run -p 8080:8080 rdownload
```

> **កំណត់ចំណាំ:** វីដេអូឯកជន (Private) ឬត្រូវការ Login មិនអាចទាញយកដោយផ្ទាល់បានទេ។ បណ្តាញសង្គមមួយចំនួនអាចកំណត់កម្រិត IP របស់ Server Cloud ដូច្នេះការប្រើលើកុំព្យូទ័រផ្ទាល់ខ្លួនច្រើនតែរលូនជាង។

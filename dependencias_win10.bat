:: 1) Python 3.10+ com "Add to PATH" marcado
:: 2) FFmpeg  -> baixe em https://www.gyan.dev/ffmpeg/builds/ (release "essentials")
::    descompacte em C:\ffmpeg e adicione C:\ffmpeg\bin ao PATH
:: 3) Instale as libs Python:
pip install PyQt5 yt-dlp
ffmpeg -version
python -c "import PyQt5, yt_dlp; print('OK')"

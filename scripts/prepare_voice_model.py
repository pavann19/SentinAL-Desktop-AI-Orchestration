"""Download voice weights before listening; this command never accesses the microphone."""
import os

from dotenv import load_dotenv
from faster_whisper.utils import download_model

if __name__ == '__main__':
    load_dotenv(override=False)
    model_id = os.getenv('SENTINAL_WHISPER_MODEL', 'small.en')
    print('Preparing local voice model:', model_id)
    print(download_model(model_id))

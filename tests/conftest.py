import os

# GUI sem tela (CI e testes locais)
os.environ["QT_QPA_PLATFORM"] = "offscreen"

"""The night's extra models, added to the reviewed registry. Import this before using it."""
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "moe-next"))
import models      # noqa: E402

MUSE = {
    "muse-q4": ("Muse-Glimmer-1.5-30B-UD-Q4_K_XL.gguf",
                "638bff03d01a73b9a6efb869f8044e629f42664e947d1fc41956cdc192d584fa"),
    "muse-rco": ("Muse-Glimmer-1.5-30B-RCO-10650M-IQ3_S_RCO.gguf",
                 "cbbe93b3786431b139775a5faebeebab91721d1e3182f209920a49a235b73d98"),
    "muse-uncensored": ("Muse-Glimmer-1.5-30B-Uncensored-RCO-10650M-IQ3_S_RCO.gguf",
                        "4f6695bf45e374ca2115ba8c8c2989314474f6d72f16bd2af273a53f2ddf69f8"),
    "muse-magnitude": ("Muse-Glimmer-1.5-30B-IQ3_XXS.gguf",
                       "f2e16f3fdda411b990fb04526c3515382f00a2fe6e30a0e3bfeeebdb2afc8f98"),
}
for name, entry in MUSE.items():
    models.FOLDERS[name], models.FILES[name], models.ARCH[name] = ".", entry, "muse-glimmer"
    models.SAMPLERS[name] = dict(models.QWEN, top_k=64)
# The same Ornith file at the temperature its maker recommends for precise coding.
models.FOLDERS["ornith-cool"], models.FILES["ornith-cool"] = models.FOLDERS["ornith"], models.FILES["ornith"]
models.ARCH["ornith-cool"] = models.ARCH["ornith"]
models.SAMPLERS["ornith-cool"] = dict(models.QWEN, temperature=.6)
models.TOTALS = HERE / "weight-totals.json"
models.driver.CLIENT = HERE / "client_night.py"

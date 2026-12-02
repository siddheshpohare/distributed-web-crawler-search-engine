# Add these pieces to your existing FastAPI app (e.g. api/main.py).
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import FileResponse

from search.indexer import index
from search.router import router as search_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    index.load()   # restore previously indexed pages from data/index.json
    yield
    index.save()   # persist on shutdown


app = FastAPI(lifespan=lifespan)   # if you already have `app`, just add lifespan=lifespan
app.include_router(search_router)
# app.include_router(your_crawl_router)   # keep your existing crawl endpoints


@app.get("/ui", include_in_schema=False)
def ui():
    return FileResponse("static/index.html")


# ---- Feeding the index from the crawler ----
# Wherever you fetch a page successfully, add:
#
#   from search.indexer import index, extract_text
#   title, text = extract_text(html)
#   index.add(url, title, text)
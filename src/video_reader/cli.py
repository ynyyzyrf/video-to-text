def main():
    import uvicorn
    uvicorn.run("video_reader.server:app", host="127.0.0.1", port=8766, workers=1, reload=False)

if __name__ == "__main__":
    main()


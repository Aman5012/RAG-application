from langchain_text_splitters import RecursiveCharacterTextSplitter
from langchain_huggingface import HuggingFaceEmbeddings
from langchain_community.vectorstores import FAISS
from langchain_core.prompts import PromptTemplate
from langchain_groq import ChatGroq 
from langchain_community.document_loaders import TextLoader,PyPDFLoader
from dotenv import load_dotenv
import os
from langchain_core.documents import Document
from groq import Groq
import cv2
from moviepy import VideoFileClip
import base64

load_dotenv()
groq_client = Groq(api_key=os.getenv("GROQ_API_KEY"))

def process_audio(file_path):
    with open(file_path, "rb") as file:
        transcription = groq_client.audio.transcriptions.create(
          file=(file_path, file.read()),
          model="whisper-large-v3",
          response_format="json",
        )
    text = transcription.text
    return [Document(page_content=text, metadata={"source": file_path, "type": "audio"})]

def process_video(file_path):
    documents = []
    
    # 1. Extract and process audio
    try:
        video = VideoFileClip(file_path)
        audio_path = file_path + ".mp3"
        if video.audio:
            video.audio.write_audiofile(audio_path, logger=None)
            audio_docs = process_audio(audio_path)
            for doc in audio_docs:
                doc.metadata["type"] = "video_audio"
            documents.extend(audio_docs)
            os.remove(audio_path)
    except Exception as e:
        print(f"Audio extraction failed or no audio: {e}")

    # 2. Extract frames and use Vision
    try:
        cap = cv2.VideoCapture(file_path)
        fps = cap.get(cv2.CAP_PROP_FPS)
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        
        # We sample at most 8 frames (at least 1 frame every 5 seconds) to be fast and avoid rate limits
        min_interval_sec = 5
        max_sampled_frames = 8
        video_duration_sec = total_frames / fps if fps > 0 else 0
        
        if video_duration_sec > min_interval_sec * max_sampled_frames:
            interval_sec = int(video_duration_sec / max_sampled_frames)
        else:
            interval_sec = min_interval_sec
            
        frame_interval = int(fps * interval_sec) if fps > 0 else 150
        
        frame_count = 0
        frames_to_process = []
        
        while cap.isOpened():
            ret, frame = cap.read()
            if not ret:
                break
                
            if frame_count % frame_interval == 0:
                _, buffer = cv2.imencode('.jpg', frame)
                base64_image = base64.b64encode(buffer).decode('utf-8')
                time_sec = int(frame_count // fps) if fps > 0 else 0
                frames_to_process.append((time_sec, base64_image))
                
            frame_count += 1
            
        cap.release()

        # Process frames concurrently using ThreadPoolExecutor for speed
        if frames_to_process:
            from concurrent.futures import ThreadPoolExecutor

            def describe_frame(item):
                import time
                import random
                time_sec, base64_img = item
                max_retries = 3
                for attempt in range(max_retries):
                    try:
                        chat_completion = groq_client.chat.completions.create(
                            messages=[
                                {
                                    "role": "user",
                                    "content": [
                                        {"type": "text", "text": "Describe exactly what is happening in this image. Keep it concise."},
                                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{base64_img}"}}
                                    ]
                                }
                            ],
                            model="meta-llama/llama-4-scout-17b-16e-instruct",
                            temperature=0.3
                        )
                        desc = chat_completion.choices[0].message.content
                        return f"[Video Timestamp: {time_sec}s]: {desc}"
                    except Exception as e:
                        # Check for rate limit error (status code 429 or matching string)
                        is_rate_limit = False
                        if hasattr(e, 'status_code') and e.status_code == 429:
                            is_rate_limit = True
                        elif "429" in str(e) or "rate limit" in str(e).lower():
                            is_rate_limit = True

                        if is_rate_limit and attempt < max_retries - 1:
                            wait_time = (attempt + 1) * 3 + random.uniform(1, 3)
                            print(f"Rate limit hit at {time_sec}s. Retrying in {wait_time:.2f}s (Attempt {attempt+1}/{max_retries})...")
                            time.sleep(wait_time)
                            continue

                        print(f"Error describing frame at {time_sec}s: {e}")
                        return f"[Video Timestamp: {time_sec}s]: [Visual description unavailable]"

            with ThreadPoolExecutor(max_workers=4) as executor:
                descriptions = list(executor.map(describe_frame, frames_to_process))
            
            if descriptions:
                combined_visuals = "\n".join(descriptions)
                documents.append(Document(page_content=combined_visuals, metadata={"source": file_path, "type": "video_visuals"}))
            
    except Exception as e:
        print(f"Video frame extraction failed: {e}")
        
    return documents
load_dotenv()
llm = ChatGroq(
    model="llama-3.3-70b-versatile",  # or other Groq models like "mixtral-8x7b-32768"
    temperature=0.7,
    groq_api_key=os.getenv("GROQ_API_KEY")  # Optional: it will auto-load from env
)
def document_loader(file_path):
    """
    if it is in .txt then we will call Textloader 
    if it is in pdf format then we will call PyPDFloader
    if it is an audio/video file, we extract text via Whisper and Vision APIs
    """
    file_lower = file_path.lower()
    if file_lower.endswith(".txt"):  
        loader=TextLoader(file_path)
        documents=loader.load()
    elif file_lower.endswith(".pdf"):
        loader=PyPDFLoader(file_path)
        documents=loader.load()
    elif file_lower.endswith((".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".wma", ".mpeg", ".mpg")):
        documents = process_audio(file_path)
    elif file_lower.endswith((".mp4", ".mov", ".webm", ".avi", ".mkv", ".flv", ".wmv", ".3gp")):
        documents = process_video(file_path)
    else:
        raise ValueError("file not supported")    
    return documents


def ingest_document(documents):
    # if metadatas is None:
    #     if metadatas is None:
    #         metadatas = [{} for _ in documents]
    splitter=RecursiveCharacterTextSplitter(chunk_size=2000,chunk_overlap=20)
# text=[doc_1,doc_2,doc_3]
    # metadatas=[{"source":"internal_notes","doc_id":1},{"source":"internal_notes","doc_id":2},{"source":"internal_notes","doc_id":3}]
    docs=splitter.split_documents(documents)
    
    for i in range(len(docs)):
        docs[i].metadata["chunk_id"]=i       

    embeddings=HuggingFaceEmbeddings(model_name="sentence-transformers/all-MiniLM-L6-v2")
    vector_store = FAISS.from_documents(docs, embeddings)
    return vector_store

def retrieve_content(vector_store,query):
    retrieval_score=vector_store.similarity_search_with_score(query,k=10)
    if not retrieval_score:
        return None, None
    
    content=[]
    extradata=[]
    
    for doc,score in retrieval_score:
        content.append(doc.page_content)
        extradata.append({
            "source":doc.metadata.get("source"),
            "chunk_id":doc.metadata.get("chunk_id"),
            "score":float(score)
        })   

    concatinated_content="\n\n".join(content)
    return concatinated_content,extradata 

def llm_call(vector_store,question):
    concatinated_content,extradata=retrieve_content(vector_store,question)
    
    # If the distance threshold filtered everything out, we don't hard-crash. 
    # We pass an empty context, and let the LLM's brain decide if it can answer.
    if concatinated_content is None:
        concatinated_content = "No direct matching content found in the document. The user is asking a general question."
        extradata = []
        
    prompt = PromptTemplate(
    template="""
    system_prompt = (
    "You are an intelligent AI assistant grounded in the provided document."
    "\n\nSTRICT RULES:"
    "\n1. GROUNDING: Use the provided CONTEXT to answer the user's question."
    "\n2. GENERAL KNOWLEDGE ALLOWED: If the user asks a question about a concept, tool, or term that is mentioned in the CONTEXT (or if they ask for an explanation of something related to the document), you MAY use your extensive general knowledge to explain it fully."
    "\n3. OFF-TOPIC REJECTION: If the user asks a question completely unrelated to the CONTEXT and unrelated to the general themes of the document, politely say: 'I can only answer questions related to the uploaded document.'"
    "\n4. NO BUZZWORDS: Avoid corporate jargon. Use simple, clear language."
    "\n5. NO META-TALK: NEVER explain your thought process. NEVER mention the 'context', 'rules', or 'document'. Just output the final answer directly and immediately."
    )

    CONTEXT:
    {content_text}

    USER QUESTION:
    {question}
    """,
    input_variables=["content_text", "question"]
)
    final_prompt=prompt.format(content_text=concatinated_content,question=question)
    result=llm.invoke(final_prompt)
    return {
        "answer": result.content,
        "sources": extradata
    }
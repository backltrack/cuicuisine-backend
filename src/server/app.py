import logging
from fastapi.staticfiles import StaticFiles
from typing_extensions import Annotated
from fastapi import FastAPI, status, Body, Depends, UploadFile, Request
from contextlib import asynccontextmanager
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from fastapi.exceptions import HTTPException
from fastapi.responses import JSONResponse, FileResponse, RedirectResponse, Response
from fastapi.encoders import jsonable_encoder
import json, os, re, tempfile, zipfile
from starlette.background import BackgroundTask
from fastapi.middleware.cors import CORSMiddleware
from starlette.exceptions import HTTPException as StarletteHTTPException

from typing import Annotated

from jose import JWTError, jwt
from passlib.context import CryptContext

from Crypto.PublicKey import RSA
from Crypto.Cipher import PKCS1_OAEP
import base64
import random, string

from server.email_sender import GmailSender

from datetime import timedelta, datetime, timezone
from os import path, mkdir, remove, listdir, rmdir, getenv

from server.model import *
from server.mongo import *
from server.migration_functions import apply_migrations
from server.recipe_import import import_recipe_from_url, RecipeImportError

from server.debugLog import log

load_dotenv()

log.info("Starting Cuicuisine server")
log.info(f"Log level set to: {logging.getLevelName(log.logger.level)}")

# Set via the SECRET_KEY_ACCESS / SECRET_KEY_REFRESH env vars.
# To generate a value: openssl rand -hex 32
SECRET_KEY_ACCESS = getenv("SECRET_KEY_ACCESS")
SECRET_KEY_REFRESH = getenv("SECRET_KEY_REFRESH")
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_SECONDES = 3600
REFRESH_TOKEN_EXPIRE_DAYS = 90  # GDPR / security: sessions expire after 90 days without use

# Bump MINIMUM_APP_VERSION when shipping breaking API or model changes.
# Bump API_VERSION on any breaking API change.
MINIMUM_APP_VERSION = "1.3.0"  # 1.3.0: diets and allergies of menus and meals (older apps erase the meal ones when saving); 1.2.0: ingredient links and categories, wine and quantity of menu dishes (older apps erase them when saving); 1.1.0: registration requires the email verification code
API_VERSION = 2

# Lifespan: run migrations at startup using the recommended async context manager
@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        if 'db' in globals():
            log.info("Checking pending database migrations")
            apply_migrations(db)
        else:
            log.info("No database instance found for migrations")
    except Exception as e:
        log.info(f"Migration check failed: {e}")
    yield

# Instantiate the FastAPI with lifespan manager
app = FastAPI(lifespan=lifespan)

app.mount("/ui", StaticFiles(directory="static",html=True))
app.mount("/downloads", StaticFiles(directory="downloads",html=False))

# CORS
origins = [
    "https://localhost:8000",
    "*"
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"]
)

# Handle exceptions
class InvalidEmailException(Exception):
    pass

class InvalidPasswordException(Exception):
    pass


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request, exc):
    if exc.status_code == status.HTTP_401_UNAUTHORIZED:
        return JSONResponse({"success": False, "error": "unauthorized_client", "detail": exc.detail}, status_code=exc.status_code)
    return JSONResponse({"success": False, "error": exc.detail}, status_code=exc.status_code)

# Security
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="token")

def verify_password(plain_password, hashed_password):
    return pwd_context.verify(plain_password, hashed_password)

def get_password_hash(password):
    return pwd_context.hash(password)

def authenticate_user(email: str, password: str):

    user = getUserByEmail(email=email)
    if not user:
        raise InvalidEmailException
    if not verify_password(password, user.hashed_password) or user.disabled:
        raise InvalidPasswordException
    return user

def validate_access_token(token: str):
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = jwt.decode(token, SECRET_KEY_ACCESS, algorithms=[ALGORITHM])
        id: str = payload.get("sub")
        return id, payload.get("iat")
    except JWTError:
        raise credentials_exception

def validate_refresh_token(token: str):
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = jwt.decode(token, SECRET_KEY_REFRESH, algorithms=[ALGORITHM])
        exp: datetime = datetime.fromtimestamp(payload.get("exp"))
        id: str = payload.get("sub")
        return id, exp, payload.get("iat")
    except JWTError:
        raise credentials_exception

# RSA decryption for passwords
def decrypt_data(data):
    decoded_data = base64.b64decode(data)

    pem_path = "src/private_key.pem" if getenv("ENV") == "production" else "private_key.pem"
    with open(pem_path, "r") as k:
        key = RSA.importKey(k.read())

    decipher = PKCS1_OAEP.new(key)
    return decipher.decrypt(decoded_data).decode()

# Security emails

def randomword(length):
   letters = string.ascii_lowercase
   return ''.join(random.choice(letters) for i in range(length))

def sendVerificationEmail(email: str) -> str:
    '''Sends the code that proves the user owns the address; returns the code.'''
    securityCode = randomword(6).upper()
    GmailSender().send(
        dest=email,
        topic="Cuicuisine - email verification",
        msg=f"Your Cuicuisine verification code: {securityCode}\n"
            f"Votre code de vérification Cuicuisine : {securityCode}\n\n"
            "Valid for 15 minutes. If you did not create an account, ignore this email.\n"
            "Valable 15 minutes. Si vous n'avez pas créé de compte, ignorez cet email.",
    )
    return securityCode

def sendResetEmail(email) -> str:
    '''function that send a password reset email to the user's email, and returns the security code.'''
    securityCode = randomword(8).upper()
    GmailSender().send(
        dest=email,
        topic="Cuicuisine forgotten password",
        msg=f"Open Cuicuisine and use the following code to reset your password : {securityCode}"
    )
    return securityCode
    

def isTokenStillValid(user, issuedAt) -> bool:
    """Tokens issued before the last password change are refused: changing the
    password closes the other sessions (the app logs in again with the new one)."""
    changedAt = getattr(user, 'passwordChangedAt', None)
    if changedAt is None:
        return True
    if issuedAt is None:
        return False
    return int(issuedAt) >= int(changedAt.replace(tzinfo=changedAt.tzinfo or timezone.utc).timestamp())

# Token gesture
def create_access_token(data: dict | None = None):
    to_encode = data.copy()
    expire = datetime.now(timezone.utc) + timedelta(seconds=ACCESS_TOKEN_EXPIRE_SECONDES)
    to_encode.update({"exp": expire, "iat": int(datetime.now(timezone.utc).timestamp())})
    encoded_jwt = jwt.encode(to_encode, SECRET_KEY_ACCESS, algorithm=ALGORITHM)
    return encoded_jwt, expire

def create_refresh_token(data: dict | None = None):
    to_encode = data.copy()
    expire = datetime.now(timezone.utc) + timedelta(days=REFRESH_TOKEN_EXPIRE_DAYS)
    to_encode.update({"exp": expire, "iat": int(datetime.now(timezone.utc).timestamp())})
    encoded_jwt = jwt.encode(to_encode, SECRET_KEY_REFRESH, algorithm=ALGORITHM)
    return encoded_jwt, expire

async def get_current_user(token: Annotated[str, Depends(oauth2_scheme)]):
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        id, issuedAt = validate_access_token(token)
    except JWTError:
        raise credentials_exception
    user = getUserById(id=id)
    if user is None or not isTokenStillValid(user, issuedAt):
        raise credentials_exception
    return user

async def get_current_active_user(
    current_user: Annotated[User, Depends(get_current_user)]
):
    if current_user.disabled:
        raise HTTPException(status_code=400, detail="Inactive user")
    return current_user


# routes
@app.get("/")
async def redirect_to_static(request: Request):
    return RedirectResponse(request.base_url.path + "ui/", status_code=302)

@app.get("/test_connexion", response_model=bool)
async def test_connection():
    return True

@app.post("/email_exists", response_model=bool)
async def email_exists(
    data: dict = Body(...)
):
    user = getUserByEmail(email=data['email'])
    return bool(user) 


@app.post("/token", response_model=Token)
async def login_for_access_token(
    form_data: Annotated[OAuth2PasswordRequestForm, Depends()]
):
    try:
        pwd = decrypt_data(form_data.password)
        email = decrypt_data(form_data.username)

        user = authenticate_user(email, pwd)
        
        access_token, access_token_expiration_time = create_access_token(data={"sub": str(user.id)})
        refresh_token, refresh_token_expiration_time = create_refresh_token(data={"sub": str(user.id)})
        return {"access_token": access_token, "refresh_token": refresh_token, "token_type": "bearer"} #, "expires_in": int(access_token_expiration_time.timestamp()), "refresh_token_expires_in": int(refresh_token_expiration_time.timestamp())

    except InvalidEmailException:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email",
            headers={"WWW-Authenticate": "Bearer"},
        )
    except InvalidPasswordException:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    except Exception as e:
        log.debug(e)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="unauthorized",
            headers={"WWW-Authenticate": "Bearer"},
        )

@app.post("/register/send_code", response_model=dict)
async def send_registration_code(json_data: dict = Body(...)):
    """Step 1 of the registration: sends a code to the (RSA encrypted) email.
    status: 'sent' | 'exists' | 'too_many'"""
    email = decrypt_data(json_data.get('email', ''))
    if getUserByEmail(email=email):
        return {'status': 'exists'}
    if not canSendVerificationCode(email):
        return {'status': 'too_many'}
    code = sendVerificationEmail(email)
    addVerificationCode(email, code)
    return {'status': 'sent'}

@app.post("/register", response_model=Token)
async def register_for_access_token(
    form_data: Annotated[OAuth2PasswordRequestForm, Depends()]
):
    # if password too weak:
    #     raise HTTPException(
    #         status_code=status.HTTP_401_UNAUTHORIZED,
    #         detail="Incorrect password",
    #         headers={"WWW-Authenticate": "Bearer"},
    #     )

    email = decrypt_data(form_data.username)
    user = getUserByEmail(email=email)
    if user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Email already exists",
            headers={"WWW-Authenticate": "Bearer"},
        )
    # the email verification code travels in the OAuth2 "scope" field
    code = form_data.scopes[0] if form_data.scopes else ''
    if not code or not checkVerificationCode(email, code):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid verification code",
            headers={"WWW-Authenticate": "Bearer"},
        )
    removeVerificationCodes(email)
    try:
        pwd = decrypt_data(form_data.password)
        default_name = email.split('@')[0] if '@' in email else email
        user = addUser(name=default_name, email=email, password=get_password_hash(pwd))

        access_token, access_token_expiration_time = create_access_token(data={"sub": str(user.id)})
        refresh_token, refresh_token_expiration_time = create_refresh_token(data={"sub": str(user.id)})
        return {"access_token": access_token, "refresh_token": refresh_token, "token_type": "bearer"} #, "expires_in": int(access_token_expiration_time.timestamp()), "refresh_token_expires_in": int(refresh_token_expiration_time.timestamp())

    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="unauthorized",
            headers={"WWW-Authenticate": "Bearer"},
        )


@app.post("/refresh_token", response_model=Token|None)
async def refresh_access_token(form_data: Annotated[MyOAuth2RefreshRequestForm, Depends()]):
    id, exp, issuedAt = validate_refresh_token(form_data.refresh_token)
    user = getUserById(id)
    if user and isTokenStillValid(user, issuedAt):
        access_token, access_token_expiration_time = create_access_token(data={"sub": id})
        return {"access_token": access_token, "refresh_token": form_data.refresh_token, "token_type": "bearer"} #, "expires_in": int(access_token_expiration_time.timestamp()), "refresh_token_expires_in": int(exp.timestamp())}
    return None

@app.post("/change/add", status_code=status.HTTP_200_OK, response_model=bool)
async def add_change(
    current_user: Annotated[User, Depends(get_current_active_user)],
    json_data: dict = Body(...)
):
    if 'objectType' in json_data.keys() and 'objectId' in json_data.keys() and 'changeId' in json_data.keys() and 'operationType' in json_data.keys():
        return addChange(changeId=json_data['changeId'], objectType=json_data['objectType'], operationType=int(json_data['operationType']), objectId=json_data['objectId'])
    return False

@app.get("/change/newer_count/{id}", response_model=int|None)
async def get_newer_changes_count(
    current_user: Annotated[User, Depends(get_current_active_user)],
    id: str
):
    result, changes = getChangesAfter(changeId=id, userId=str(current_user.id))
    if result:
        return len(changes)
    return None

@app.get("/change/get/{id}", response_model=dict)
async def get_changes(
    current_user: Annotated[User, Depends(get_current_active_user)],
    id: str
):
    result, changes = getChangesAfter(changeId=id, userId=str(current_user.id))
    log.debug(f"Changes fetched:  result={result}, changes={changes}")
    return {'success': result, 'changes': changes}
    

@app.get("/users/me", response_model=User)
async def read_users_me(
    current_user: Annotated[User, Depends(get_current_active_user)]
):
    return current_user

@app.post("/users/me/change_password/", status_code=status.HTTP_200_OK, response_model=bool)
async def change_password(
    current_user: Annotated[User, Depends(get_current_active_user)],
    json_data: dict = Body(...)
):
    data = NewUserPasswordRequest(**json_data)
    old_pwd = decrypt_data(data.old_pwd)
    new_pwd = decrypt_data(data.new_pwd)

    user = getUserById(current_user.id)

    if verify_password(old_pwd, user.hashed_password):
        return updateUserPassword(current_user.id, get_password_hash(new_pwd))
    return False
    
@app.post("/users/request_password_recovery/", status_code=status.HTTP_200_OK, response_model=Result)
async def request_password_recovery(
    email: str = Body(...)
):
    """Send forgotten password email"""
    
    if email:
        user = getUserByEmail(email=email)
        
        if user:
            code = sendResetEmail(email)
            if code:
                addResult = addRecoveryRequest(email, code)
                if addResult:
                    return Result(result=True)
                return Result(result=False, reason="Failed to add code to db")
            return Result(result=False, reason="Failed to send code by email")

    return  Result(result=False, reason="Invalid email")

@app.post("/users/password_recovery/", status_code=status.HTTP_200_OK, response_model=Result)
async def password_recovery(
    json_data: dict = Body(...)
):
    data = RecoverPasswordRequest(**json_data)
    email = decrypt_data(data.email)
    pwd = decrypt_data(data.encrypted_password)
    code = decrypt_data(data.security_code)

    checkResult = checkRecoveryCode(email, code)

    if checkResult.result:
        removeAllRecoveriesForEmail(email)
        user = getUserByEmail(email=email)
        if updateUserPassword(user.id, get_password_hash(pwd)):
            return Result(result=True)
        return Result(result=False, reason="User update failed")
        
    return checkResult



@app.post('/users/me/update', response_description="Update user", status_code=status.HTTP_200_OK, response_model=dict)
async def update_user_me(
    current_user: Annotated[User, Depends(get_current_active_user)],
    json_data: dict = Body(...)
):
    update = UpdateUserRequest(**json_data)
    data = update.dump()
    id = data.pop('id')
    requestDate = datetime.fromisoformat(data.pop('requestDate', None)) if 'requestDate' in data else None

    user = getUserById(id)
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    if requestDate and user.lastUpdate.astimezone(timezone.utc) > requestDate:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Conflict")

    ack, lastUpdate = updateUser(str(current_user.id), data)
    if not ack:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Server error")
    return {'success': True, 'dateTime': lastUpdate}

@app.delete('/users/me/delete', response_description="Delete user", status_code=status.HTTP_200_OK, response_model=dict)
async def delete_user_me(
    current_user: Annotated[User, Depends(get_current_active_user)]
):
    ack = deleteUser(current_user.id)
    if not ack:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Server error")
    return {'success': True}

def _imageExtension(file: str) -> str:
    """Pictures are stored without extension: guess it from the first bytes."""
    with open(file, 'rb') as f:
        head = f.read(12)
    if head.startswith(b'\xff\xd8'):
        return '.jpg'
    if head.startswith(b'\x89PNG'):
        return '.png'
    if head[:4] == b'RIFF' and head[8:12] == b'WEBP':
        return '.webp'
    return ''

@app.get('/users/me/export', status_code=status.HTTP_200_OK)
def export_my_data(
    current_user: Annotated[User, Depends(get_current_active_user)]
):
    """GDPR access / portability: zip with donnees.json (everything about the
    user) and the pictures of the recipes of their books.

    Sync route (run in the thread pool: zipping hundreds of MB must not block
    the other requests); the zip is written to a temporary file, not to
    memory, and deleted once sent."""
    userId = str(current_user.id)
    user = getUserById(userId)
    books, pictures = [], []
    for book in getUserBooks(userId):
        recipes = []
        for recipeId in book.recipeIds:
            recipe = getRecipeById(recipeId)
            if isinstance(recipe, Recipe):
                recipes.append(jsonable_encoder(recipe))
                pictures += [(recipeId, imageId) for imageId in recipe.pictures]
        books.append({
            'id': str(book.id),
            'name': book.name,
            'myAccess': AccessLevel(book.access.get(userId, AccessLevel.READ)).name.lower(),
            'tags': jsonable_encoder(book.tags),
            'bookIngredients': jsonable_encoder(book.bookIngredients),
            'recipes': recipes,
        })
    data = {
        'exportDate': datetime.now(timezone.utc).isoformat(),
        'account': jsonable_encoder(user, exclude={'hashed_password', 'disabled', 'passwordChangedAt'}),
        'books': books,
        'shoppingLists': jsonable_encoder(getUserShoppingLists(userId)),
        'mealPlans': jsonable_encoder(getUserMealPlans(userId)),
        'wineCellar': jsonable_encoder(getCellar(userId), exclude={'id', 'userId'}),
        'accessRequestsSent': [
            {'recipeName': r.recipeName, 'date': r.creationDate.isoformat()}
            for r in access_requests_collection.find_by({'requesterId': userId}) if r is not None
        ],
    }

    fd, zipPath = tempfile.mkstemp(suffix='.zip')
    os.close(fd)
    try:
        with zipfile.ZipFile(zipPath, 'w', zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('donnees.json', json.dumps(data, ensure_ascii=False, indent=2))
            for recipeId, imageId in pictures:
                file = path.join(STORAGE_DIR, recipeId, imageId)
                if path.isfile(file):
                    # pictures are already compressed: store them as they are (much faster)
                    archive.write(file, f'photos/{recipeId}/{imageId}{_imageExtension(file)}', compress_type=zipfile.ZIP_STORED)
    except Exception:
        remove(zipPath)
        raise
    return FileResponse(
        zipPath,
        media_type='application/zip',
        filename='cuicuisine-export.zip',
        background=BackgroundTask(remove, zipPath),
    )

# WINE CELLAR: private, read-only copy of the user's PLOC cellar (wines in stock)

@app.get('/cellar', response_model=dict)
async def get_cellar(
    current_user: Annotated[User, Depends(get_current_active_user)]
):
    cellar = getCellar(str(current_user.id))
    if not cellar:
        return {'importDate': None, 'wines': []}
    return {'importDate': cellar.importDate, 'wines': jsonable_encoder(cellar.wines)}

@app.get('/cellar/info', response_model=dict)
async def get_cellar_info(
    current_user: Annotated[User, Depends(get_current_active_user)]
):
    """Import date only: the app fetches the cellar when it changed."""
    cellar = getCellar(str(current_user.id))
    return {'importDate': cellar.importDate if cellar else None}

@app.post('/cellar/import', status_code=status.HTTP_200_OK, response_model=dict)
async def import_cellar(
    current_user: Annotated[User, Depends(get_current_active_user)],
    json_data: dict = Body(...)
):
    request = CellarImportRequest(**json_data)
    wines = [w for w in request.wines if w.stock > 0]  # only what is in stock
    ack, importDate = replaceCellar(str(current_user.id), wines)
    if not ack:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Server error")
    return {'importDate': importDate, 'count': len(wines)}

@app.delete('/cellar', status_code=status.HTTP_200_OK, response_model=bool)
async def delete_cellar(
    current_user: Annotated[User, Depends(get_current_active_user)]
):
    return deleteCellar(str(current_user.id))

@app.get('/users/me/fetchall', response_model=dict)
async def fetch_all(
    current_user: Annotated[User, Depends(get_current_active_user)]
):
    books = getUserBooks(current_user.id)
    data = {'books': [], 'recipes': [], 'lastChange': getLastUserChangeId(current_user.id)}
    for book in books:
        data['books'].append(str(book.id))
        data['recipes'] += book.recipeIds.copy()

    return data

@app.get('/books/get/{id}', response_model=Book|None)
async def get_book(
    current_user: Annotated[User, Depends(get_current_active_user)],
    id: str
):
    book: Book = getBookById(id)
    if book:
        if str(current_user.id) in book.users:
            return book
        
@app.get('/books/get_users/{id}', response_model=dict|None)
async def get_book_usernames(
    current_user: Annotated[User, Depends(get_current_active_user)],
    id: str
):
    book: Book = getBookById(id)

    if book:
        if str(current_user.id) in book.users and book.access[str(current_user.id)] >= AccessLevel.READ:
            usernames = {}
            for userId in book.users:
                user = getUserById(userId)
                usernames[userId] = user.name
            return usernames
    

@app.post('/books/update', response_description="Update book", status_code=status.HTTP_200_OK, response_model=dict)
async def update_book(
    current_user: Annotated[User, Depends(get_current_active_user)],
    json_data: dict = Body(...)
):
    update = UpdateBookRequest(**json_data)
    data = update.dump()
    id = data.pop('id')
    requestDate = datetime.fromisoformat(data.pop('requestDate', None)) if 'requestDate' in data else None

    book = getBookById(id)
    if not book:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Book not found")
    if str(current_user.id) not in book.users or book.access[str(current_user.id)] < AccessLevel.WRITE:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not authorized")
    if requestDate and book.lastUpdate.astimezone(timezone.utc) > requestDate:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Conflict")

    ack, lastUpdate = updateBookSet(id, data)
    if not ack:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Server error")
    return {'success': True, 'dateTime': lastUpdate}

@app.get('/books/revokeme/{id}', response_description="Remove user from book", status_code=status.HTTP_200_OK, response_model=dict)
async def revoke_me_from_book(
    current_user: Annotated[User, Depends(get_current_active_user)],
    id: str
):
    book: Book = getBookById(id)
    if not book or str(current_user.id) not in book.users:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Book not found")
    if book.access[str(current_user.id)] == AccessLevel.OWN:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Owner cannot leave their own book")

    book.users.remove(str(current_user.id))
    book.access.pop(str(current_user.id), None)
    result, lastUpdate = updateBookSet(id, {'users': book.users, 'access': book.access})
    if not result:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Server error")
    return {'success': True, 'dateTime': lastUpdate}

@app.put('/books/create', response_description="Create book", status_code=status.HTTP_201_CREATED, response_model=dict)
async def create_book(
    current_user: Annotated[User, Depends(get_current_active_user)],
    form_data: Annotated[AddBookRequestForm, Depends()]
):
    ack, lastUpdate = addBook(
        id=form_data.id,
        name=form_data.name,
        recipeIds=[],
        users=[str(current_user.id)],
        access={str(current_user.id): 2},
        tags=form_data.tags,
        bookIngredients=form_data.bookIngredients
    )
    if not ack:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Server error")
    return {'success': True, 'lastUpdate': lastUpdate}

@app.delete('/books/delete', response_description="Delete book", status_code=status.HTTP_200_OK, response_model=dict)
async def delete_book(
    current_user: Annotated[User, Depends(get_current_active_user)],
    id: str = Body(...)
):
    book = getBookById(id) if id else None
    if not isinstance(book, Book):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Book not found")
    if str(current_user.id) not in book.users or book.access[str(current_user.id)] != AccessLevel.OWN:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not authorized")
    if not deleteBook(id):
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Server error")
    return {'success': True}

@app.get('/recipes/get/{id}', response_model=Recipe|None)
async def get_recipe(
    current_user: Annotated[User, Depends(get_current_active_user)],
    id: str
):
    recipe: Recipe = getRecipeById(id)

    if recipe:
        access = getRecipeUserAccess(userId=current_user.id, recipeId=id)
        if access != None:
            return recipe

@app.post('/recipes/update', response_description="Update recipe", status_code=status.HTTP_200_OK, response_model=dict)
async def update_recipe(
    current_user: Annotated[User, Depends(get_current_active_user)],
    json_data: dict = Body(...)
):
    update = UpdateRecipeRequest(**json_data)
    data = update.dump()
    id = data.pop('id')
    requestDate = datetime.fromisoformat(data.pop('requestDate', None))

    access = getRecipeUserAccess(userId=current_user.id, recipeId=id)
    if access is None or access < AccessLevel.WRITE:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not authorized")

    recipe = getRecipeById(id)
    if not recipe:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Recipe not found")
    log.debug("requestDate: " + str(requestDate))
    log.debug("recipe.lastUpdate: " + str(recipe.lastUpdate))
    if requestDate and recipe.lastUpdate.astimezone(timezone.utc) > requestDate:
        log.debug("Conflict detected")
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Conflict")

    ack, lastUpdate = updateRecipe(id, data)
    if not ack:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Server error")
    return {'success': True, 'dateTime': lastUpdate}

@app.put('/recipes/create', response_description="Create recipe", status_code=status.HTTP_201_CREATED, response_model=dict)
async def create_recipe(
    current_user: Annotated[User, Depends(get_current_active_user)],
    form_data: Annotated[AddRecipeRequestForm, Depends()]
):
    book = getBookById(form_data.bookId)
    if not book:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Book not found")
    if str(current_user.id) not in book.users or book.access[str(current_user.id)] < AccessLevel.WRITE:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not authorized")

    ack_recipe, lastUpdate = addRecipe(id=form_data.id, name=form_data.name)
    if not ack_recipe:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Server error")

    book.recipeIds.append(str(form_data.id))
    updateBookSet(book.id, {'recipeIds': book.recipeIds})
    return {'success': True, 'lastUpdate': lastUpdate}

@app.get('/books/join/{id}', response_model=bool)
async def join_book(
    current_user: Annotated[User, Depends(get_current_active_user)],
    id: str
):
    book: Book = getBookById(id)
    if book:
        if str(current_user.id) not in book.users:
            joinBook(id, str(current_user.id))
            addChange(
                changeId=str(ObjectId()),
                objectType='book',
                operationType=OperationType.UPDATE,
                objectId=id
            )
            return True
    return False

@app.delete('/recipes/delete', response_description="Delete recipe", status_code=status.HTTP_200_OK, response_model=dict)
async def delete_recipe_endpoint(
    current_user: Annotated[User, Depends(get_current_active_user)],
    id: str = Body(...)
):
    recipe = getRecipeById(id) if id else None
    if not isinstance(recipe, Recipe):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Recipe not found")
    access = getRecipeUserAccess(userId=current_user.id, recipeId=id)
    if access is None or access != AccessLevel.OWN:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not authorized")
    success, book_id, book_last_update = deleteRecipe(id)
    if not success:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Server error")
    response: dict = {'success': True}
    if book_id and book_last_update:
        response['bookId'] = book_id
        response['bookLastUpdate'] = book_last_update.isoformat()
    return response
## Images
@app.post("/image/upload", status_code=status.HTTP_200_OK, response_model=dict)
async def uploadFile(
    current_user: Annotated[User, Depends(get_current_active_user)],
    file: UploadFile,
    info: Annotated[ImageInfoForm, Depends()]
):
    log.debug(f"Uploading file: recipeId={info.recipeId}, imageId={info.imageId}, filename={file.filename}, content_type={file.content_type}")
    if not path.exists("storage/"):
        mkdir("storage/")
    
    if not path.exists(f"storage/{info.recipeId}"):
        mkdir(f"storage/{info.recipeId}")

    try:
        with open(f"storage/{info.recipeId}/{info.imageId}", "wb") as out_file:
            content = await file.read()
            out_file.write(content)
        log.debug("File uploaded successfully")
        return {'success': True}
    except Exception as e:
        log.debug("Error uploading file:", e)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Server error")

@app.get("/image/download/{recipeId}/{imageId}", status_code=status.HTTP_200_OK)
async def downloadFile(
    current_user: Annotated[User, Depends(get_current_active_user)],
    recipeId: str,
    imageId: str
):
    if imageId and recipeId:
        imagePath = f"storage/{recipeId}/{imageId}"
        access = getRecipeUserAccess(userId=current_user.id, recipeId=recipeId)
        if access != None:
            if path.isfile(imagePath):
                return FileResponse(path=imagePath, media_type='application/octet-stream', filename=imageId)

@app.delete("/image/delete", status_code=status.HTTP_200_OK, response_model=dict)
async def deleteFile(
    current_user: Annotated[User, Depends(get_current_active_user)],
    data: dict = Body(...)
):
    if 'recipeId' not in data or 'imageId' not in data:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Missing recipeId or imageId")

    recipeId = data['recipeId']
    imageId = data['imageId']
    imagePath = f"storage/{recipeId}/{imageId}"
    folderPath = f"storage/{recipeId}"

    access = getRecipeUserAccess(userId=current_user.id, recipeId=recipeId)
    if access is None or access < AccessLevel.WRITE:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not authorized")
    if not path.isfile(imagePath):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Image not found")

    remove(imagePath)
    if len(listdir(folderPath)) == 0:
        rmdir(folderPath)
    return {'success': True}

# SHOPPING LISTS

def _get_shopping_list_or_raise(listId: str, userId, minimumAccess: int) -> ShoppingList:
    shoppingList = getShoppingListById(listId)
    if not shoppingList:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Shopping list not found")
    access = getShoppingListUserAccess(str(userId), shoppingList)
    if access is None or access < minimumAccess:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not authorized")
    return shoppingList

@app.get('/shopping/lists', response_model=list)
async def get_shopping_lists(
    current_user: Annotated[User, Depends(get_current_active_user)]
):
    """Ids and last update of the user's lists (creates the personal list if needed).
    The app reconciles its local lists with this: missing ones were deleted or left."""
    ensurePersonalShoppingList(str(current_user.id))
    return [{'id': str(l.id), 'lastUpdate': l.lastUpdate} for l in getUserShoppingLists(str(current_user.id))]

@app.get('/shopping/get/{id}', response_model=ShoppingList|None)
async def get_shopping_list(
    current_user: Annotated[User, Depends(get_current_active_user)],
    id: str
):
    return _get_shopping_list_or_raise(id, current_user.id, AccessLevel.READ)

@app.post('/shopping/create', status_code=status.HTTP_201_CREATED, response_model=dict)
async def create_shopping_list(
    current_user: Annotated[User, Depends(get_current_active_user)],
    json_data: dict = Body(...)
):
    request = CreateShoppingListRequest(**json_data)
    ack, lastUpdate = addShoppingList(ObjectId(request.id), request.name, str(current_user.id))
    if not ack:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Server error")
    return {'success': True, 'dateTime': lastUpdate}

@app.post('/shopping/update', status_code=status.HTTP_200_OK, response_model=dict)
async def update_shopping_list(
    current_user: Annotated[User, Depends(get_current_active_user)],
    json_data: dict = Body(...)
):
    request = UpdateShoppingListRequest(**json_data)
    _get_shopping_list_or_raise(request.id, current_user.id, AccessLevel.WRITE)
    ack, lastUpdate = renameShoppingList(request.id, request.name)
    if not ack:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Server error")
    return {'success': True, 'dateTime': lastUpdate}

@app.delete('/shopping/delete', status_code=status.HTTP_200_OK, response_model=dict)
async def delete_shopping_list(
    current_user: Annotated[User, Depends(get_current_active_user)],
    id: str = Body(...)
):
    shoppingList = _get_shopping_list_or_raise(id, current_user.id, AccessLevel.OWN)
    if shoppingList.personal:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="The personal list cannot be deleted")
    if not deleteShoppingList(id):
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Server error")
    return {'success': True}

@app.post('/shopping/items/upsert', status_code=status.HTTP_200_OK, response_model=dict)
async def upsert_shopping_items(
    current_user: Annotated[User, Depends(get_current_active_user)],
    json_data: dict = Body(...)
):
    """Adds or replaces items, one by one (no whole-list conflict)."""
    request = ShoppingItemsUpsertRequest(**json_data)
    _get_shopping_list_or_raise(request.listId, current_user.id, AccessLevel.WRITE)
    ack, lastUpdate = upsertShoppingItems(request.listId, request.items)
    if not ack:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Server error")
    return {'success': True, 'dateTime': lastUpdate}

@app.post('/shopping/items/delete', status_code=status.HTTP_200_OK, response_model=dict)
async def delete_shopping_items(
    current_user: Annotated[User, Depends(get_current_active_user)],
    json_data: dict = Body(...)
):
    request = ShoppingItemsDeleteRequest(**json_data)
    _get_shopping_list_or_raise(request.listId, current_user.id, AccessLevel.WRITE)
    ack, lastUpdate = deleteShoppingItems(request.listId, request.itemIds)
    if not ack:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Server error")
    return {'success': True, 'dateTime': lastUpdate}

@app.get('/shopping/get_users/{id}', response_model=dict)
async def get_shopping_list_usernames(
    current_user: Annotated[User, Depends(get_current_active_user)],
    id: str
):
    """Names of the list members, by user id."""
    shoppingList = _get_shopping_list_or_raise(id, current_user.id, AccessLevel.READ)
    usernames = {}
    for userId in shoppingList.users:
        user = getUserById(userId)
        if user:
            usernames[userId] = user.name
    return usernames

@app.get('/shopping/join/{id}', response_model=bool)
async def join_shopping_list(
    current_user: Annotated[User, Depends(get_current_active_user)],
    id: str
):
    """Joins a shared list (members can edit it). Personal lists cannot be joined."""
    shoppingList = getShoppingListById(id)
    if not shoppingList:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Shopping list not found")
    if shoppingList.personal:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="The personal list cannot be shared")
    if str(current_user.id) in shoppingList.users:
        return True
    return joinShoppingList(id, str(current_user.id))

@app.get('/shopping/leave/{id}', response_model=bool)
async def leave_shopping_list(
    current_user: Annotated[User, Depends(get_current_active_user)],
    id: str
):
    """A member leaves a list. The owner deletes it instead."""
    shoppingList = _get_shopping_list_or_raise(id, current_user.id, AccessLevel.READ)
    if shoppingList.ownerId == str(current_user.id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="The owner cannot leave the list")
    return leaveShoppingList(id, str(current_user.id))

@app.post('/shopping/remove_user', response_model=bool)
async def remove_shopping_list_user(
    current_user: Annotated[User, Depends(get_current_active_user)],
    json_data: dict = Body(...)
):
    """The owner removes a member."""
    request = ShoppingRemoveUserRequest(**json_data)
    shoppingList = _get_shopping_list_or_raise(request.listId, current_user.id, AccessLevel.OWN)
    if request.userId == shoppingList.ownerId:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="The owner cannot be removed")
    return leaveShoppingList(request.listId, request.userId)

# MEAL PLANS (same sharing model as shopping lists: members can edit)

def _get_meal_plan_or_raise(planId: str, userId, minimumAccess: int) -> MealPlan:
    mealPlan = getMealPlanById(planId)
    if not mealPlan:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Meal plan not found")
    access = getSharedUserAccess(str(userId), mealPlan)
    if access is None or access < minimumAccess:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not authorized")
    return mealPlan

@app.get('/mealplans/list', response_model=list)
async def get_meal_plans(
    current_user: Annotated[User, Depends(get_current_active_user)]
):
    """Ids and last update of the user's meal plans (the app reconciles with it)."""
    return [{'id': str(p.id), 'lastUpdate': p.lastUpdate} for p in getUserMealPlans(str(current_user.id))]

@app.get('/mealplans/get/{id}', response_model=MealPlan|None)
async def get_meal_plan(
    current_user: Annotated[User, Depends(get_current_active_user)],
    id: str
):
    return _get_meal_plan_or_raise(id, current_user.id, AccessLevel.READ)

@app.post('/mealplans/create', status_code=status.HTTP_201_CREATED, response_model=dict)
async def create_meal_plan(
    current_user: Annotated[User, Depends(get_current_active_user)],
    json_data: dict = Body(...)
):
    request = CreateMealPlanRequest(**json_data)
    ack, lastUpdate = addMealPlan(ObjectId(request.id), request.name, str(current_user.id), request.startDate, request.endDate)
    if not ack:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Server error")
    return {'success': True, 'dateTime': lastUpdate}

@app.post('/mealplans/update', status_code=status.HTTP_200_OK, response_model=dict)
async def update_meal_plan(
    current_user: Annotated[User, Depends(get_current_active_user)],
    json_data: dict = Body(...)
):
    """Name, period, diets."""
    request = UpdateMealPlanRequest(**json_data)
    _get_meal_plan_or_raise(request.id, current_user.id, AccessLevel.WRITE)
    data = request.model_dump(exclude_none=True)
    data.pop('id')
    ack, lastUpdate = updateMealPlan(request.id, data)
    if not ack:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Server error")
    return {'success': True, 'dateTime': lastUpdate}

@app.delete('/mealplans/delete', status_code=status.HTTP_200_OK, response_model=dict)
async def delete_meal_plan(
    current_user: Annotated[User, Depends(get_current_active_user)],
    id: str = Body(...)
):
    _get_meal_plan_or_raise(id, current_user.id, AccessLevel.OWN)
    if not deleteMealPlan(id):
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Server error")
    return {'success': True}

@app.post('/mealplans/meals/upsert', status_code=status.HTTP_200_OK, response_model=dict)
async def upsert_meals(
    current_user: Annotated[User, Depends(get_current_active_user)],
    json_data: dict = Body(...)
):
    """Adds or replaces meals (with their dishes), one by one."""
    request = MealsUpsertRequest(**json_data)
    _get_meal_plan_or_raise(request.planId, current_user.id, AccessLevel.WRITE)
    ack, lastUpdate = upsertMeals(request.planId, request.meals)
    if not ack:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Server error")
    return {'success': True, 'dateTime': lastUpdate}

@app.post('/mealplans/meals/delete', status_code=status.HTTP_200_OK, response_model=dict)
async def delete_meals(
    current_user: Annotated[User, Depends(get_current_active_user)],
    json_data: dict = Body(...)
):
    request = MealsDeleteRequest(**json_data)
    _get_meal_plan_or_raise(request.planId, current_user.id, AccessLevel.WRITE)
    ack, lastUpdate = deleteMeals(request.planId, request.mealIds)
    if not ack:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Server error")
    return {'success': True, 'dateTime': lastUpdate}

@app.get('/mealplans/get_users/{id}', response_model=dict)
async def get_meal_plan_usernames(
    current_user: Annotated[User, Depends(get_current_active_user)],
    id: str
):
    mealPlan = _get_meal_plan_or_raise(id, current_user.id, AccessLevel.READ)
    usernames = {}
    for userId in mealPlan.users:
        user = getUserById(userId)
        if user:
            usernames[userId] = user.name
    return usernames

@app.get('/mealplans/join/{id}', response_model=bool)
async def join_meal_plan(
    current_user: Annotated[User, Depends(get_current_active_user)],
    id: str
):
    mealPlan = getMealPlanById(id)
    if not mealPlan:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Meal plan not found")
    if str(current_user.id) in mealPlan.users:
        return True
    return joinMealPlan(id, str(current_user.id))

@app.get('/mealplans/leave/{id}', response_model=bool)
async def leave_meal_plan(
    current_user: Annotated[User, Depends(get_current_active_user)],
    id: str
):
    mealPlan = _get_meal_plan_or_raise(id, current_user.id, AccessLevel.READ)
    if mealPlan.ownerId == str(current_user.id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="The owner cannot leave the meal plan")
    return leaveMealPlan(id, str(current_user.id))

@app.post('/mealplans/remove_user', response_model=bool)
async def remove_meal_plan_user(
    current_user: Annotated[User, Depends(get_current_active_user)],
    json_data: dict = Body(...)
):
    request = MealPlanRemoveUserRequest(**json_data)
    mealPlan = _get_meal_plan_or_raise(request.planId, current_user.id, AccessLevel.OWN)
    if request.userId == mealPlan.ownerId:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="The owner cannot be removed")
    return leaveMealPlan(request.planId, request.userId)

# ACCESS REQUESTS: a menu member asks for read access to the book of a dish, or
# the reader of a recipe for the book of a recipe linked to one of its
# ingredients. The requester never learns the book name nor its owners; only
# owners answer.

@app.post('/books/request_access', response_model=dict)
async def request_book_access(
    current_user: Annotated[User, Depends(get_current_active_user)],
    json_data: dict = Body(...)
):
    request = RecipeAccessRequest(**json_data)
    # only for a recipe the user was shown somewhere: no probing of random recipes
    if request.fromRecipeId:
        # an ingredient of a recipe the user can read is linked to it
        sourceBook = getRecipeBook(request.fromRecipeId)
        source = getRecipeById(request.fromRecipeId)
        if not sourceBook or not isinstance(source, Recipe) or str(current_user.id) not in sourceBook.users:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Recipe not found")
        if not any(i.recipeId == request.recipeId for i in source.recipeIngredients):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Recipe not linked to this one")
        target = getRecipeById(request.recipeId)
        recipeName = target.name if isinstance(target, Recipe) else ''
    elif request.mealPlanId:
        mealPlan = _get_meal_plan_or_raise(request.mealPlanId, current_user.id, AccessLevel.READ)
        dish = next((d for m in mealPlan.meals for d in m.dishes if d.recipeId == request.recipeId), None)
        if dish is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Recipe not in this menu")
        recipeName = dish.recipeName
    else:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="mealPlanId or fromRecipeId required")
    book = getRecipeBook(request.recipeId)
    if not book:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Recipe not found")
    if str(current_user.id) in book.users:
        return {'status': 'already_member'}
    if not addAccessRequest(str(book.id), str(current_user.id), current_user.name, recipeName):
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Server error")
    return {'status': 'sent'}

@app.get('/books/access_requests_count', response_model=dict)
async def get_access_requests_count(
    current_user: Annotated[User, Depends(get_current_active_user)]
):
    """Pending requests per owned book: {bookId: count} (books without request omitted)."""
    counts = {}
    for bookId in getOwnedBookIds(str(current_user.id)):
        n = len(getAccessRequests(bookId))
        if n > 0:
            counts[bookId] = n
    return counts

@app.get('/books/access_requests/{id}', response_model=list)
async def get_book_access_requests(
    current_user: Annotated[User, Depends(get_current_active_user)],
    id: str
):
    book = getBookById(id)
    if not book or book.access.get(str(current_user.id)) != AccessLevel.OWN:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not authorized")
    return [{'id': str(r.id), 'requesterName': r.requesterName, 'recipeName': r.recipeName,
             'creationDate': r.creationDate} for r in getAccessRequests(id)]

@app.post('/books/access_requests/answer', response_model=bool)
async def answer_access_request(
    current_user: Annotated[User, Depends(get_current_active_user)],
    json_data: dict = Body(...)
):
    """Accept (read access) or decline; the request is removed either way."""
    answer = AnswerAccessRequest(**json_data)
    request = getAccessRequestById(answer.requestId)
    if not request:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Request not found")
    book = getBookById(request.bookId)
    if not book or book.access.get(str(current_user.id)) != AccessLevel.OWN:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not authorized")
    if answer.accept and request.requesterId not in book.users:
        joinBook(request.bookId, request.requesterId)  # read access
        addChange(changeId=str(ObjectId()), objectType='book', operationType=OperationType.UPDATE, objectId=request.bookId)
    return deleteAccessRequest(answer.requestId)

_IMPORT_ERROR_STATUS = {
    'invalid_url': status.HTTP_400_BAD_REQUEST,
    'fetch_failed': status.HTTP_502_BAD_GATEWAY,
    'no_recipe': status.HTTP_422_UNPROCESSABLE_ENTITY,
}

@app.post("/import/recipe", status_code=status.HTTP_200_OK, response_model=dict)
def import_recipe(
    current_user: Annotated[User, Depends(get_current_active_user)],
    json_data: dict = Body(...)
):
    """Fetch a recipe page (Marmiton, 750g...) and return its schema.org Recipe, normalized.
    Sync def: the blocking HTTP fetch runs in FastAPI's thread pool."""
    url = str(json_data.get('url', '')).strip()
    try:
        return import_recipe_from_url(url)
    except RecipeImportError as e:
        raise HTTPException(status_code=_IMPORT_ERROR_STATUS.get(e.code, status.HTTP_500_INTERNAL_SERVER_ERROR), detail=e.code)

@app.get("/privacy", status_code=status.HTTP_200_OK)
async def get_privacy_contact():
    """Contact of the data controller shown in the app's privacy policy. No auth:
    the policy is shown before registration."""
    return {"contactEmail": getenv("GMAIL_ADDRESS", "")}

# APK published by the app build script: cuicuisine-<version>-<build>.apk, build =
# yymmddHH. Older builds: cuicuisine-<yymmdd>.apk (no version).
_APK_NAME = re.compile(r'^cuicuisine-(?:(\d+\.\d+\.\d+)-)?(\d+)\.apk$')

def _latestApk() -> dict | None:
    """The most recent APK of downloads/: file name, app version and build number."""
    if not path.isdir("downloads/"):
        return None
    best = None
    for file in listdir("downloads/"):
        match = _APK_NAME.match(file)
        if not match:
            continue
        version, build = match.group(1), int(match.group(2))
        if version is None:
            build *= 100  # yymmdd -> yymmddHH
        if best is None or build > best['build']:
            best = {'file': file, 'version': version, 'build': build}
    return best

@app.get("/version", status_code=status.HTTP_200_OK)
async def get_version():
    """Minimum compatible app version, current API version and latest published
    app (version + build number of the APK, None when unknown). No auth required."""
    latest = _latestApk()
    return {
        "minimum_app_version": MINIMUM_APP_VERSION,
        "api_version": API_VERSION,
        "latest_app_version": latest['version'] if latest else None,
        "latest_app_build": latest['build'] if latest else None,
    }

@app.get("/apk/get_latest", status_code=status.HTTP_200_OK, response_model=str|None)
async def get_latest():
    """Get the latest APK version"""
    latest = _latestApk()
    return "/downloads/" + latest['file'] if latest else None

@app.get("/apk/download", status_code=status.HTTP_200_OK)
async def download_latest_apk():
    """Download the latest APK with correct headers so browsers trigger a file download"""
    latest = _latestApk()
    if latest is None:
        raise HTTPException(status_code=404, detail="APK not found")
    return FileResponse(
        path=f"downloads/{latest['file']}",
        media_type="application/vnd.android.package-archive",
        filename=latest['file'],
    )
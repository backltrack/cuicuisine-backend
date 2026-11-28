from fastapi.encoders import jsonable_encoder
from pymongo import MongoClient
from server.model import *
from datetime import datetime, timezone, timedelta
from bson import ObjectId
from dotenv import load_dotenv
from os import getenv

load_dotenv()

# LOAD COLLECTIONS

client = MongoClient(getenv("MONGO_ALIAS"), int(getenv("MONGO_PORT")))
db = client['cuicuisine']

users_collection = UserRepository(db)
books_collection = BookRepository(db)
recipes_collection = RecipeRepository(db)
changes_collection = ChangeRepository(db)
recoveries_collection = RecoveryRepository(db)
shopping_lists_collection = ShoppingListRepository(db)

# CHANGES
def addChange(changeId: str, objectType: str, operationType: int, objectId: str) -> bool:
    if operationType == OperationType.DELETE:
        previous_changes = changes_collection.find_by({"objectId": objectId})
        for change in previous_changes:
            result = changes_collection.delete_by_id(change.id)

    result = changes_collection.save(
        Change(
            changeId=changeId,
            objectType=objectType,
            operationType=operationType,
            objectId=objectId,
            creationDate=datetime.now(timezone.utc)
        )
    )
    return True

def getChangesAfter(changeId: str, userId: str):
    newUserChanges = []

    lastChange: Change = changes_collection.find_one_by({'changeId': changeId})

    if not lastChange:
        return False, newUserChanges
    
    newChanges = changes_collection.find_by({'creationDate': {'$gt': lastChange.creationDate}})

    userBookIds = getUserBooksId(userId)
    userShoppingListIds = getUserShoppingListIds(userId)

    for change in newChanges:
        print(change.model_dump_json())
        if change.objectType == 'user':
            if change.objectId == userId:
                newUserChanges.append(change.model_dump())
        elif change.objectType == 'book':
            if change.objectId in userBookIds:
                newUserChanges.append(change.model_dump())
        elif change.objectType == 'recipe':
            book = getRecipeBook(change.objectId)
            if book and str(book.id) in userBookIds:
                newUserChanges.append(change.model_dump())
        elif change.objectType == 'shopping_list':
            # deleted lists have no members anymore: the app reconciles its lists
            # with /shopping/lists, this change only says "something changed"
            if change.objectId in userShoppingListIds:
                newUserChanges.append(change.model_dump())

    return True, newUserChanges

def getLastUserChangeId(userId: str) -> str|None:
    userBookIds = getUserBooksId(userId)
    sortedChanges = changes_collection.get_collection().find().sort('creationDate', -1)

    for _change in sortedChanges:
        change = Change.model_validate(_change)
        if change.objectType == 'user':
            if change.objectId == userId:
                return change.changeId
        elif change.objectType == 'book':
            if change.objectId in userBookIds:
                return change.changeId
        elif change.objectType == 'recipe':
            book = getRecipeBook(change.objectId)
            if book and str(book.id) in userBookIds:
                return change.changeId
        
# RECOVERIES
def addRecoveryRequest(email: str, code: str):
    result = recoveries_collection.save(Recovery(
        email=email,
        code=code,
        expiration_date=datetime.today() + timedelta(minutes=15)
    ))
    return True

def checkRecoveryCode(email: str, code: str) -> Result:
    recovery = recoveries_collection.find_one_by(query={'email': email, 'code': code})

    if not recovery:
        return Result(result=False, reason="Wrong code")
    if datetime.today() > recovery.expiration_date:
        return Result(result=False, reason="Code expired")
    return Result(result=True)

def removeAllRecoveriesForEmail(email: str):
    result = recoveries_collection.get_collection().delete_many(filter={"email": email})
    return True

# USER
def getUserById(id: str) -> DbUser|None:
    user = users_collection.find_one_by_id(ObjectId(id))

    if isinstance(user, DbUser):
        return user

def getUserByEmail(email: str) -> DbUser:
    user = users_collection.find_one_by({'email': email})
    
    if isinstance(user, DbUser):
        return user

def updateUser(id: str, data: dict):
    try:
        data['lastUpdate'] = datetime.now(timezone.utc)
        
        result = users_collection.get_collection().update_one(filter={"_id": ObjectId(id)}, update={'$set': data})
        print("User updated:", result.acknowledged)
        return result.acknowledged, data['lastUpdate']
    except Exception as e:
        print(e)
        return None

def updateUserPassword(id: str, password: str) -> bool:
    result = updateUser(id, {"hashed_password": password})
    return result and result[0]


def addUser(name: str, email: str, password: str) -> User:
    try:
        result = users_collection.save(DbUser(
            name=name,
            email=email,
            hashed_password=password,
            lastUpdate=datetime.now(timezone.utc)
        ))
        checked_user = getUserById(result.inserted_id)
        return checked_user
    except Exception as e:
        print(e)

def deleteUser(id: str) -> bool:
    try:
        # get books
        books = getUserBooks(id)
        # search for books that only belong to this user
        for book in books:
            if len(book.users) == 1:
                deleteBook(book.id)
        # shopping lists: delete those left without members
        for shoppingList in getUserShoppingLists(id):
            if len(shoppingList.users) <= 1 or shoppingList.personal:
                shopping_lists_collection.delete_by_id(shoppingList.id)
            else:
                leaveShoppingList(str(shoppingList.id), str(id))
        # delete user
        result = users_collection.delete_by_id(ObjectId(id))
        return result.acknowledged
    except Exception as e:
        print(e)
        return False

def getUserBooks(id:str):
    books = books_collection.find_by({"users": str(id)})
    return [b for b in books if b is not None]

def getUserBooksId(id:str):
    books = getUserBooks(id)
    return [str(book.id) for book in books]

# BOOKS
def getBookById(id: str) -> Book:
    book = books_collection.find_one_by_id(ObjectId(id))
    if isinstance(book, Book):
        return book
    
def addBook(id: ObjectId, name: str, recipeIds: list[str], users: list[str], access: dict[str, int], tags: list[str]|None = None, bookIngredients: list[BookIngredient]|None = None):
    currentTime = datetime.now(timezone.utc)
    try:
        result = books_collection.save(Book(
            id = id,
            name = name,
            recipeIds=recipeIds,
            users=users,
            access=access,
            tags=tags,
            bookIngredients=bookIngredients,
            lastUpdate=currentTime
        ))
        print("Book added:", result.acknowledged)
        return result.acknowledged, currentTime
    except Exception as e:
        print(e)
        return False, currentTime


def updateBook(id: str, data: dict):
    try:
        result = books_collection.get_collection().update_one(filter={"_id": ObjectId(id)}, update=data)
        time_now = datetime.now(timezone.utc)
        books_collection.get_collection().update_one(filter={"_id": ObjectId(id)}, update={'$set': {'lastUpdate': time_now}})
        return result.acknowledged, time_now
    except Exception as e:
        print(e)
        return False, ''
    
def updateBookSet(id: str, data: dict):
    """Replace value from book field"""
    return updateBook(id, {'$set': data})

def updateBookPush(id: str, data: dict):
    """Append book field with values"""
    return updateBook(id, {'$push': data})

def updateBookPull(id: str, data: dict):
    """Delete value from book field"""
    return updateBook(id, {'$pull': data})

def joinBook(bookId: str, userId: str):
    try:
        updateBookPush(bookId, {
            "users": userId
        })
        updateBookSet(bookId, {
            f"access.{userId}": AccessLevel.READ
        })

        
    except Exception as e:
        print(e)
        return False

def deleteBook(id: str):
    try:
        book = getBookById(id)
        for recipeId in book.recipeIds:
            recipe = getRecipeById(recipeId)
            if (isinstance(recipe, Recipe)):
                recipes_collection.delete_by_id(ObjectId(recipeId))
        result = books_collection.delete_by_id(ObjectId(id))
        return result.acknowledged

    except Exception as e:
        print(e)
        return False


# RECIPES
def getRecipeById(id: str) -> Recipe|None:
    try:
        recipe = recipes_collection.find_one_by_id(ObjectId(id))
    except Exception as e:
        print(e)

    if isinstance(recipe, Recipe):
        return recipe
    
def addRecipe(id: ObjectId, name: str):
    currentTime = datetime.now(timezone.utc)
    try:
        result = recipes_collection.save(Recipe(
            id = id,
            name = name,
            creationDate=currentTime,
            lastUpdate=currentTime
        ))
        print("Recipe added:", result.acknowledged)
        return result.acknowledged, currentTime
    except Exception as e:
        print(e)
        return False, currentTime


def updateRecipe(id: str, data: dict):
    try:
        dateNow = datetime.now(timezone.utc)
        result = recipes_collection.get_collection().update_one(filter={"_id": ObjectId(id)}, update={'$set': jsonable_encoder(data)})
        recipes_collection.get_collection().update_one(filter={"_id": ObjectId(id)}, update={'$set': {'lastUpdate': dateNow}})
        return result.acknowledged, dateNow
    except Exception as e:
        print(e)
        return False, ''


def getRecipeBook(recipeId: str):
    try:
        book = books_collection.find_one_by({'recipeIds': recipeId})
        return book
    except Exception as e:
        print(e)

def getRecipeUserAccess(userId: str, recipeId: str) -> int|None:
    book = getRecipeBook(recipeId)
    if book:
        if str(userId) in book.users:
            return book.access[str(userId)]

def deleteRecipe(id: str):
    try:
        book = getRecipeBook(id)
        book_id = str(book.id) if book else None
        book_last_update = None
        if book:
            _, book_last_update = updateBookPull(book.id, {'recipeIds': id})
        result = recipes_collection.delete_by_id(ObjectId(id))
        print("Recipe deleted:", result.acknowledged)
        return result.acknowledged, book_id, book_last_update

    except Exception as e:
        print(e)
        return False, None, None


# SHOPPING LISTS
def getUserShoppingLists(userId: str) -> list[ShoppingList]:
    lists = shopping_lists_collection.find_by({"users": str(userId)})
    return [l for l in lists if l is not None]

def getUserShoppingListIds(userId: str) -> list[str]:
    return [str(l.id) for l in getUserShoppingLists(userId)]

def getShoppingListById(id: str) -> ShoppingList|None:
    try:
        shoppingList = shopping_lists_collection.find_one_by_id(ObjectId(id))
        return shoppingList if isinstance(shoppingList, ShoppingList) else None
    except Exception as e:
        print(e)
        return None

def getShoppingListUserAccess(userId: str, shoppingList: ShoppingList) -> int|None:
    if str(userId) in shoppingList.users:
        return shoppingList.access.get(str(userId), AccessLevel.READ)
    return None

def addShoppingList(id: ObjectId, name: str, ownerId: str, personal: bool = False):
    currentTime = datetime.now(timezone.utc)
    try:
        result = shopping_lists_collection.save(ShoppingList(
            id=id,
            name=name,
            ownerId=str(ownerId),
            personal=personal,
            users=[str(ownerId)],
            access={str(ownerId): AccessLevel.OWN},
            items=[],
            lastUpdate=currentTime
        ))
        return result.acknowledged, currentTime
    except Exception as e:
        print(e)
        return False, currentTime

def ensurePersonalShoppingList(userId: str) -> None:
    """Every user has one personal list: created on first need, server side,
    so that two offline devices cannot create two of them."""
    if shopping_lists_collection.find_one_by({"ownerId": str(userId), "personal": True}) is None:
        addShoppingList(ObjectId(), "", str(userId), personal=True)

def _updateShoppingList(id: str, filter_extra: dict, update: dict):
    time_now = datetime.now(timezone.utc)
    update.setdefault('$set', {})['lastUpdate'] = time_now
    result = shopping_lists_collection.get_collection().update_one(
        filter={"_id": ObjectId(id), **filter_extra}, update=update)
    return result, time_now

def renameShoppingList(id: str, name: str):
    try:
        result, time_now = _updateShoppingList(id, {}, {'$set': {'name': name}})
        return result.acknowledged, time_now
    except Exception as e:
        print(e)
        return False, None

def upsertShoppingItems(id: str, items: list[ShoppingItem]):
    """Item by item, atomically: concurrent edits of different items never conflict,
    the last write wins for the same item."""
    try:
        time_now = None
        for item in items:
            data = item.model_dump()
            result, time_now = _updateShoppingList(id, {'items.id': item.id}, {'$set': {'items.$': data}})
            if result.matched_count == 0:
                result, time_now = _updateShoppingList(id, {}, {'$push': {'items': data}})
        return True, time_now or datetime.now(timezone.utc)
    except Exception as e:
        print(e)
        return False, None

def deleteShoppingItems(id: str, itemIds: list[str]):
    try:
        result, time_now = _updateShoppingList(id, {}, {'$pull': {'items': {'id': {'$in': itemIds}}}})
        return result.acknowledged, time_now
    except Exception as e:
        print(e)
        return False, None

def joinShoppingList(id: str, userId: str):
    try:
        _updateShoppingList(id, {}, {
            '$addToSet': {'users': str(userId)},
            '$set': {f'access.{userId}': AccessLevel.WRITE},
        })
        return True
    except Exception as e:
        print(e)
        return False

def leaveShoppingList(id: str, userId: str):
    try:
        _updateShoppingList(id, {}, {
            '$pull': {'users': str(userId)},
            '$unset': {f'access.{userId}': ''},
        })
        return True
    except Exception as e:
        print(e)
        return False

def deleteShoppingList(id: str):
    try:
        result = shopping_lists_collection.delete_by_id(ObjectId(id))
        return result.acknowledged
    except Exception as e:
        print(e)
        return False

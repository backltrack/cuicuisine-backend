#!/usr/bin/python3

import json
from typing import Annotated, Union
from typing_extensions import Annotated
from fastapi.param_functions import Form, Doc

from pydantic import AliasChoices, BaseModel, Field, field_validator
from pydantic_mongo import AbstractRepository, ObjectIdField
from bson import ObjectId
from datetime import datetime

from enum import IntEnum

class UpdateStatusCode(IntEnum):
    SUCCESS = 0
    NOT_AUTHORIZED = 1
    OBJECT_NOT_FOUND = 2
    CONFLICT = 3
    SERVER_ERROR = 4

class OperationType(IntEnum):
    CREATE = 0
    DELETE = 1
    UPDATE = 2

class AccessLevel(IntEnum):
    READ = 0
    WRITE = 1
    OWN = 2

class RequestBase:
    def dump(self, exclude_empty=True):
        data = self.__dict__.copy()
        to_exclude = []
        if exclude_empty:
            for key in data.keys():
                if data[key] is None or data[key] == (None,):
                    to_exclude.append(key)
            for key in to_exclude:
                data.pop(key)
        return data

class Result(BaseModel, RequestBase):
    result: bool
    reason: str = ''

class Token(BaseModel):
    access_token: str
    #expires_in: int
    refresh_token: str
    #refresh_token_expires_in: int
    token_type: str

class TokenData(BaseModel):
    id: str | None = None


class IngredientAisle(BaseModel):
    """Aisle chosen by a user for an ingredient (name normalized by the app)."""
    name: str
    aisle: str

class User(BaseModel):
    id: ObjectIdField = None
    name: str
    email: str
    favoriteRecipes: list[str] | None = []
    # shopping list aisles, per user (None = app defaults)
    aisles: list[str] | None = None
    ingredientAisles: list[IngredientAisle] | None = None
    lastUpdate: datetime

class DbUser(User):
    disabled: bool = False
    hashed_password: str
    passwordChangedAt: datetime | None = None  # tokens issued before are refused

class Ingredient(BaseModel):
    bookIngredientId: str
    # no quantity ("salt", "pepper") is stored as 0, like the app does
    quantity: float = 0
    # the app sends "unit" / "density": accepted too (they were dropped before)
    unitOverride: str | None = Field(default=None, validation_alias=AliasChoices('unitOverride', 'unit'))
    densityOverride: float | None = Field(default=None, validation_alias=AliasChoices('densityOverride', 'density'))
    # recipe this ingredient is made with ("pâte brisée" -> its recipe), any book
    recipeId: str | None = None

    @field_validator('unitOverride', 'recipeId', mode='before')
    @classmethod
    def _empty_to_none(cls, value):
        return None if value == '' else value

    @field_validator('quantity', mode='before')
    @classmethod
    def _none_quantity_to_zero(cls, value):
        return 0 if value is None else value

class BookIngredient(BaseModel):
    id: str
    name: str
    unit: str
    density: float | None = 0

class Tag(BaseModel):
    id: str
    name: str
    category: str | None = None

class Book(BaseModel):
    id: ObjectIdField = None
    name: str
    recipeIds: list[str] = []
    users: list[str]
    access: dict[str, int] ## to change
    bookIngredients: list[BookIngredient] = []
    tags: list[Tag] = []
    lastUpdate: datetime

class RecipeStep(BaseModel):
    name: str | None = None
    step: str
    time: int

class Comment(BaseModel):
    userId: str
    comment: str
    initials: str

class IngredientSection(BaseModel):
    """Category of a recipe's ingredients ("Sauce"): name and index of its
    first ingredient in recipeIngredients (ingredients are not changed)."""
    name: str = ''
    start: int = 0

class Recipe(BaseModel):
    id: ObjectIdField = None
    name: str
    pictures: list[str] = []
    preparationTime: int = 0
    cookingTime: int = 0
    waitingTime: int = 0
    tags: list[str] = []
    quantity: int = 2
    quantityType: str = "personnes"
    recipeIngredients: list[Ingredient] = []
    steps: list[RecipeStep] = []
    comments: list[Comment] = []
    creationDate: datetime
    lastUpdate: datetime
    # no wine goes with this recipe: the app proposes none
    noWine: bool = False
    ingredientSections: list[IngredientSection] = []

class ShoppingSource(BaseModel):
    """Recipe an item quantity comes from."""
    recipeId: str
    recipeName: str
    quantity: float | None = None

class ShoppingItem(BaseModel):
    id: str
    name: str
    quantity: float | None = None
    unit: str = 'none'
    aisle: str = ''
    checked: bool = False
    sources: list[ShoppingSource] = []

class ShoppingList(BaseModel):
    id: ObjectIdField = None
    name: str
    ownerId: str
    personal: bool = False  # the mandatory default list of its owner, never shared
    users: list[str] = []
    access: dict[str, int] = {}
    items: list[ShoppingItem] = []
    lastUpdate: datetime

class PlannedDish(BaseModel):
    id: str
    recipeId: str
    recipeName: str  # copy: shown even to members without access to the recipe
    course: str = 'main'  # starter | main | dessert | other
    customCourse: str = ''
    # wine chosen for the dish ('' = none): PLOC id in the chooser's cellar,
    # label and color copied so that every member sees it
    wineId: str = ''
    wineLabel: str = ''
    wineColor: str = ''
    # quantity in the recipe's own unit ("2 tartes") when it is not counted in
    # persons; 0 = the recipe's quantity
    quantity: int = 0

class PlannedMeal(BaseModel):
    id: str
    date: str  # YYYY-MM-DD
    type: str = 'lunch'  # breakfast | lunch | snack | dinner | other
    customLabel: str = ''
    guests: int = 2
    dishes: list[PlannedDish] = []
    # diets of this meal on top of the menu's (vegetarian, no_peanut...) and
    # custom excluded ingredients, as typed
    diets: list[str] = []
    excludedIngredients: list[str] = []

class MealPlan(BaseModel):
    id: ObjectIdField = None
    name: str
    ownerId: str
    startDate: str  # YYYY-MM-DD
    endDate: str
    users: list[str] = []
    access: dict[str, int] = {}
    meals: list[PlannedMeal] = []
    lastUpdate: datetime
    # diets of the whole menu (vegetarian, no_peanut...) and custom excluded
    # ingredients, as typed
    diets: list[str] = []
    excludedIngredients: list[str] = []

class AccessRequest(BaseModel):
    """A user asks the owners of a book for read access (a recipe of a shared
    menu belongs to a book they cannot see)."""
    id: ObjectIdField = None
    bookId: str
    requesterId: str
    requesterName: str
    recipeName: str  # the dish that triggered the request, shown to the owner
    creationDate: datetime

class AccessRequestRepository(AbstractRepository[AccessRequest]):
    class Meta:
        collection_name = 'access_requests'

class RecipeAccessRequest(BaseModel):
    """Access to the book of [recipeId], asked from where the user saw it:
    a dish of a menu they belong to, or an ingredient of a recipe they can
    read that is linked to it."""
    recipeId: str
    mealPlanId: str | None = None
    fromRecipeId: str | None = None

class AnswerAccessRequest(BaseModel):
    requestId: str
    accept: bool

class CellarWine(BaseModel):
    """A wine in stock, imported read-only from the PLOC app (Vins.csv + Caves.csv)."""
    id: str  # PLOC IdVin
    name: str
    vintage: str = ''
    color: str = ''  # Rouge, Blanc, Rosé, Effervescent, Liquoreux, Muté, Orange
    stock: int = 0
    country: str = ''
    region: str = ''
    appellation: str = ''
    grapes: list[str] = []
    apogeeFrom: int | None = None
    apogeeTo: int | None = None
    servingTemperature: str = ''
    locations: list[str] = []  # "<cellar> · <row>/<column>"

class Cellar(BaseModel):
    """Private wine cellar of a user: replaced as a whole by each import."""
    id: ObjectIdField = None
    userId: str
    importDate: datetime
    wines: list[CellarWine] = []

class CellarRepository(AbstractRepository[Cellar]):
    class Meta:
        collection_name = 'cellars'

class CellarImportRequest(BaseModel):
    wines: list[CellarWine]

class Change(BaseModel):
    id: ObjectIdField = None
    changeId: str
    objectType: str
    operationType: int
    objectId: str
    creationDate: datetime

class Recovery(BaseModel):
    id: ObjectIdField = None
    email: str
    code: str
    expiration_date: datetime

class EmailVerification(BaseModel):
    """Code sent to check an email address before creating an account."""
    id: ObjectIdField = None
    email: str
    code: str
    creationDate: datetime
    expiration_date: datetime

class EmailVerificationRepository(AbstractRepository[EmailVerification]):
    class Meta:
        collection_name = 'email_verifications'

class Migration(BaseModel):
    id: ObjectIdField = None
    version: int
    description: str
    applied_at: datetime

class UserRepository(AbstractRepository[DbUser]):
   class Meta:
      collection_name = 'users'

class BookRepository(AbstractRepository[Book]):
   class Meta:
      collection_name = 'books'

class RecipeRepository(AbstractRepository[Recipe]):
   class Meta:
      collection_name = 'recipes'

class ChangeRepository(AbstractRepository[Change]):
    class Meta:
        collection_name = 'changes'

class RecoveryRepository(AbstractRepository[Recovery]):
    class Meta:
        collection_name = 'recoveries'

class ShoppingListRepository(AbstractRepository[ShoppingList]):
    class Meta:
        collection_name = 'shopping_lists'

class MealPlanRepository(AbstractRepository[MealPlan]):
    class Meta:
        collection_name = 'meal_plans'

class MigrationRepository(AbstractRepository[Migration]):
    class Meta:
        collection_name = 'migrations'

class UpdateUserRequest(BaseModel, RequestBase):
    id: str
    name: str|None = None
    email: str|None = None
    favoriteRecipes: list[str]|None = None
    aisles: list[str]|None = None
    ingredientAisles: list[IngredientAisle]|None = None
    requestDate: str|None = None

    def dump(self, exclude_empty=True):
        data = super().dump(exclude_empty)
        if 'ingredientAisles' in data:
            data['ingredientAisles'] = [a.model_dump() for a in data['ingredientAisles']]
        return data

class CreateShoppingListRequest(BaseModel):
    id: str
    name: str

class UpdateShoppingListRequest(BaseModel):
    id: str
    name: str

class ShoppingItemsUpsertRequest(BaseModel):
    listId: str
    items: list[ShoppingItem]

class ShoppingRemoveUserRequest(BaseModel):
    listId: str
    userId: str

class CreateMealPlanRequest(BaseModel):
    id: str
    name: str
    startDate: str
    endDate: str

class UpdateMealPlanRequest(BaseModel):
    id: str
    name: str|None = None
    startDate: str|None = None
    endDate: str|None = None
    diets: list[str]|None = None
    excludedIngredients: list[str]|None = None

class MealsUpsertRequest(BaseModel):
    planId: str
    meals: list[PlannedMeal]

class MealsDeleteRequest(BaseModel):
    planId: str
    mealIds: list[str]

class MealPlanRemoveUserRequest(BaseModel):
    planId: str
    userId: str

class ShoppingItemsDeleteRequest(BaseModel):
    listId: str
    itemIds: list[str]

class NewUserPasswordRequest(BaseModel, RequestBase):
    old_pwd: str
    new_pwd: str

class RecoverPasswordRequest(BaseModel, RequestBase):
    email: str
    encrypted_password: str
    security_code: str

class AddBookRequestForm:
    def __init__(
        self,
        *,
        id: Annotated[str, Form()],
        name: Annotated[str, Form()],
        tags: Annotated[str, Form()] = "[]",
        bookIngredients: Annotated[str, Form()] = "[]"
    ):
        self.id = ObjectId(id)
        self.name = name
        self.tags = [Tag(**t) for t in json.loads(tags)]
        self.bookIngredients = [BookIngredient(**bi) for bi in json.loads(bookIngredients)]


class UpdateBookRequest(BaseModel, RequestBase):
        id: str
        name: str|None = None
        recipeIds: list[str]|None = None
        users: list[str]|None = None
        access: dict[str, int]|None = None
        tags: list[Tag]|None = None
        bookIngredients: list[BookIngredient]|None = None
        requestDate: str|None = None

        def dump(self, exclude_empty=True):
            data = super().dump(exclude_empty)
            if 'tags' in data:
                data['tags'] = [tag.model_dump() for tag in data['tags']]
            if 'bookIngredients' in data:
                data['bookIngredients'] = [ingredient.model_dump() for ingredient in data['bookIngredients']]
            return data

class AddRecipeRequestForm:
    def __init__(
        self,
        id: Annotated[
            str,
            Form()
        ],
        name: Annotated[
            str,
            Form()
        ],
        bookId: Annotated[
            str,
            Form()
        ]
    ):
        self.id = ObjectId(id)
        self.name = name
        self.bookId = bookId

class UpdateRecipeRequest(BaseModel, RequestBase):
        id: str
        name: str|None = None
        pictures: list[str]|None = None
        preparationTime: int|None = None,
        cookingTime: int|None = None,
        waitingTime: int|None = None,
        tags: list[str]|None = None,
        quantity: int|None = None,
        quantityType: str|None = None,
        recipeIngredients: list[Ingredient]|None = None,
        steps: list[RecipeStep]|None = None,
        comments: list[Comment]|None = None
        noWine: bool|None = None
        ingredientSections: list[IngredientSection]|None = None
        requestDate: str|None = None


class MyOAuth2RefreshRequestForm:
    def __init__(
        self,
        *,
        grant_type: Annotated[
            Union[str, None],
            Form(pattern="refresh_token"),
            Doc(
                """
                The OAuth2 spec says it is required and MUST be the fixed string
                "password". Nevertheless, this dependency class is permissive and
                allows not passing it. If you want to enforce it, use instead the
                `OAuth2PasswordRequestFormStrict` dependency.
                """
            ),
        ] = None,
        refresh_token: Annotated[
            str,
            Form(),
            Doc(
                """
                `username` string. The OAuth2 spec requires the exact field name
                `username`.
                """
            ),
        ],
        client_id: Annotated[
            Union[str, None],
            Form(),
            Doc(
                """
                If there's a `client_id`, it can be sent as part of the form fields.
                But the OAuth2 specification recommends sending the `client_id` and
                `client_secret` (if any) using HTTP Basic auth.
                """
            ),
        ] = None,
        client_secret: Annotated[
            Union[str, None],
            Form(),
            Doc(
                """
                If there's a `client_password` (and a `client_id`), they can be sent
                as part of the form fields. But the OAuth2 specification recommends
                sending the `client_id` and `client_secret` (if any) using HTTP Basic
                auth.
                """
            ),
        ] = None,
    ):
        self.grant_type = grant_type
        self.refresh_token = refresh_token
        self.client_id = client_id
        self.client_secret = client_secret

class ImageInfoForm:
    def __init__(
        self,
        *,
        recipeId: Annotated[
            str,
            Form()
        ],
        imageId: Annotated[
            str,
            Form()
        ]
    ):
        self.recipeId = recipeId
        self.imageId = imageId


    
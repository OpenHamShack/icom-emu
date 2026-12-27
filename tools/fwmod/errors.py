"""Stable refusal codes. Callers branch on code; detail is for a person."""

MESSAGES = {
    'E_RECIPE': 'The recipe is malformed or uses an unsupported field.',
    'E_HEX': 'Use lowercase hexadecimal text in this field.',
    'E_EXPECT_TOO_LONG': 'The recipe quotes too many original bytes; use a digest.',
    'E_REPLACE_LENGTH': 'Replacement bytes must have the same length as expected bytes.',
    'E_EXPECT_MISMATCH': 'The bytes do not match the recipe; choose the correct stock firmware.',
    'E_MD5_MISMATCH': 'The data digest does not match; choose an undamaged stock file.',
    'E_PADDING_NOT_ZERO': 'The declared free space contains data.',
    'E_OVERLAP': 'Two operations write the same bytes; choose compatible recipes.',
    'E_BOUNDS': 'The write is outside the declared writable region.',
    'E_BUDGET': 'The build exceeds a storage or memory budget; use a smaller modification.',
    'E_WRONG_RADIO': 'The recipe or table is for another radio.',
    'E_WRONG_RELEASE': 'The recipe or table is for another firmware release.',
    'E_UNKNOWN_FIRMWARE': 'No stock release table matches this file.',
    'E_CODEC': 'The container format is invalid or has no registered codec.',
    'E_NO_TABLE': 'This firmware has no proven table for the feature.',
    'E_ASSET_NOT_IN_CONTAINER': 'This asset lives on factory flash and is not written by updates.',
    'E_TABLE': 'The release table is malformed or its evidence does not match the file.',
    'E_RESTRICTED': 'This recipe needs the operator restriction gate.',
    'E_GROUP': 'Choose only one recipe from this group.',
    'E_PARAMETER': 'A feature parameter is invalid or unsupported.',
    'E_OUTPUT_PATH': 'Firmware output must stay in private storage or outside the repository.',
    'E_INTERNAL': 'The encoded output failed verification; no output may be used.',
}

class RecipeError(ValueError):
    def __init__(self, message: str, code: str = 'E_PARAMETER'):
        if code not in MESSAGES:
            raise ValueError(f'unknown refusal code {code}')
        self.code = code
        self.message = message
        self.ui_message = MESSAGES[code]
        super().__init__(message)

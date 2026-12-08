//! Public, scope-independent help for the closed /manage/v1 error vocabulary.
use crate::Error;

pub struct ErrorHelp {
    pub code: &'static str,
    pub message: &'static str,
    pub cause: &'static str,
    pub recovery: &'static str,
}

macro_rules! catalogue {
    ($(($error:ident, $code:literal, $message:literal, $cause:literal, $recovery:literal)),+ $(,)?) => {
        impl Error {
            pub fn help(self) -> ErrorHelp {
                match self {
                    $(Self::$error => ErrorHelp {
                        code: $code, message: $message, cause: $cause, recovery: $recovery
                    }),+
                }
            }
        }
        pub const ERROR_KINDS: &[Error] = &[$(Error::$error),+];
    };
}

catalogue![
    (
        InvalidRequest,
        "INVALID_REQUEST",
        "The request format is invalid.",
        "A field, value or operation does not match the management contract.",
        "Use the supported request format and check the field identified by the pointer."
    ),
    (
        Unauthorized,
        "UNAUTHORIZED",
        "The operation requires current management authorization.",
        "The credential or scoped role could not authorize this request.",
        "Sign in with a current human management credential and check the required role for the scope."
    ),
    (
        NotFound,
        "NOT_FOUND",
        "The resource or operation is unavailable in this scope.",
        "The scoped lookup returned no accessible result.",
        "Check the selected tenant, project and reference against your authorized listing."
    ),
    (
        RevisionConflict,
        "REVISION_CONFLICT",
        "The selected revision is out of date.",
        "The owner found a different revision, checkpoint or generation.",
        "Read the current state, review the change and preview again."
    ),
    (
        IdempotencyConflict,
        "IDEMPOTENCY_CONFLICT",
        "This request key conflicts with a previous request.",
        "The key already identifies a different operation or request body.",
        "Retry the original unchanged request. Use a new key only for a new operation."
    ),
    (
        LimitExceeded,
        "LIMIT_EXCEEDED",
        "The request exceeded an owner limit.",
        "The operation exceeded a bounded input, page, scan or storage allowance.",
        "Use a supported smaller request or page. If the complete operation must fit, consult the owner about the applicable limit."
    ),
    (
        Unavailable,
        "UNAVAILABLE",
        "The operation could not be completed.",
        "A required owner, selected input or consistent read was unavailable.",
        "Check the configured owner and current inputs. Check the receipt before retrying a mutation with its original key."
    ),
    (
        InvalidPolicy,
        "INVALID_POLICY",
        "Policy validation refused this operation.",
        "The policy violates an applicable requirement.",
        "Review the validation result and revise the draft before retrying."
    ),
    (
        ActiveDependents,
        "ACTIVE_DEPENDENTS",
        "Active dependencies prevent this change.",
        "The owner still has required references to this version.",
        "Review the dependency list and migrate or retire the dependents before retrying."
    ),
    (
        Unsupported,
        "UNSUPPORTED",
        "The selected profile does not support this operation.",
        "The requested capability is unavailable for this profile.",
        "Check the profile and choose an operation it supports."
    ),
    (
        ProtectedContract,
        "PROTECTED_CONTRACT",
        "This core contract is protected.",
        "Management cannot change a core security contract.",
        "Use a permitted custom namespace for extensions."
    ),
    (
        InvalidContract,
        "INVALID_CONTRACT",
        "The custom contract operation was refused.",
        "The definition or requested transition violates the contract profile.",
        "Check the schema validation results, namespace and current lifecycle state."
    ),
    (
        IncompatibleContract,
        "INCOMPATIBLE_CONTRACT",
        "The proposed contract version is incompatible.",
        "The compatibility rules reject this publication.",
        "Review the compatibility diff and use a major version for breaking changes."
    ),
    (
        InvalidPack,
        "INVALID_PACK",
        "The pack operation was refused.",
        "The pack failed verification or a lifecycle prerequisite.",
        "Verify the pack again and review its current state and prerequisites."
    ),
    (
        PackConflict,
        "PACK_CONFLICT",
        "The proposed pack conflicts with an active pack.",
        "The active pack set cannot admit this combination.",
        "Review the verified conflicts and resolve them before attempting activation."
    ),
];

impl ErrorHelp {
    pub fn description(&self) -> String {
        format!(
            "{} {} {} See management-help.html#{}",
            self.message, self.cause, self.recovery, self.code
        )
    }
}

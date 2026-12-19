package meteorcloud

import (
	"errors"
	"fmt"
)

// Error kinds. Every error the SDK returns is an [*Error] whose kind can be
// tested with [errors.Is]:
//
//	if errors.Is(err, meteorcloud.ErrUnavailable) { ... }
var (
	// ErrConfiguration: the endpoint or token is missing, malformed or unreadable.
	ErrConfiguration = errors.New("meteorcloud: configuration")
	// ErrAuthentication: the token is missing, invalid, expired or revoked.
	ErrAuthentication = errors.New("meteorcloud: authentication")
	// ErrPermission: the application may not do this (stream or command permission).
	ErrPermission = errors.New("meteorcloud: permission denied")
	// ErrValidation: the request was refused as invalid; repeating it unchanged will not help.
	ErrValidation = errors.New("meteorcloud: validation")
	// ErrNotFound: the item does not exist or is not visible to this application.
	ErrNotFound = errors.New("meteorcloud: not found")
	// ErrRateLimited: too many requests for this credential and the retry time ran out.
	ErrRateLimited = errors.New("meteorcloud: rate limited")
	// ErrUnavailable: MeteorCloud could not be reached or is overloaded and the
	// retry time ran out. Nothing from a failed publish may be assumed stored;
	// publishing again with the same message ids is safe.
	ErrUnavailable = errors.New("meteorcloud: unavailable")
	// ErrPublish: the service rejected a message (Code says why).
	ErrPublish = errors.New("meteorcloud: message rejected")
	// ErrCommand: a command ended in a state other than SUCCEEDED.
	ErrCommand = errors.New("meteorcloud: command failed")
	// ErrCommandTimeout: waiting for a command took longer than allowed. It is also an ErrCommand.
	ErrCommandTimeout = errors.New("meteorcloud: command wait timed out")
	// ErrClosed: the client or subscription is closed.
	ErrClosed = errors.New("meteorcloud: closed")
)

// Error is an SDK error. Code is the service's machine-readable code, for
// example "forbidden_stream", when the error came from MeteorCloud.
type Error struct {
	Kind    error
	Code    string
	Message string
	// Status is the HTTP status, 0 when the error did not come from a response.
	Status int
	// Command is set for ErrCommand and ErrCommandTimeout: the command as last seen.
	Command *Command
	// Err is the underlying cause, such as a network error.
	Err error
}

func newError(kind error, code, message string, status int) *Error {
	return &Error{Kind: kind, Code: code, Message: message, Status: status}
}

func (e *Error) Error() string {
	if e.Code != "" {
		return fmt.Sprintf("%s [%s]", e.Message, e.Code)
	}
	return e.Message
}

// Is makes errors.Is(err, ErrUnavailable) and the like work.
func (e *Error) Is(target error) bool {
	return target == e.Kind || (e.Kind == ErrCommandTimeout && target == ErrCommand)
}

func (e *Error) Unwrap() error { return e.Err }

// errorFromResponse maps an HTTP error answer to an SDK error.
func errorFromResponse(status int, code, message string) *Error {
	if message == "" {
		message = fmt.Sprintf("MeteorCloud answered HTTP %d", status)
	}
	var kind error
	switch {
	case status == 401:
		kind = ErrAuthentication
	case status == 403:
		kind = ErrPermission
	case status == 404:
		kind = ErrNotFound
	case status == 429:
		kind = ErrRateLimited
	case status >= 500:
		kind = ErrUnavailable
	default:
		kind = ErrValidation
	}
	return newError(kind, code, message, status)
}

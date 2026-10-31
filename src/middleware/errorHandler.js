/**
 * Custom Error Class for application-level errors
 */
export class AppError extends Error {
  constructor(message, status = 500) {
    super(message);
    this.status = status;
    this.isOperational = true;
    Error.captureStackTrace(this, this.constructor);
  }
}

/**
 * Global Error Handling Middleware
 */
export const errorHandler = (err, req, res, next) => {
  const status = err.status || 500;
  const message = err.message || 'Internal server error';

  // Log the error for the developer
  console.error(`[Error] ${req.method} ${req.url} — ${message}`);
  if (status === 500) {
    console.error(err.stack);
  }

  res.status(status).json({
    status: status >= 500 ? 'error' : 'fail',
    error: message,
  });
};

/**
 * Wrapper for async routes to catch errors and pass them to the error handler.
 */
export const catchAsync = (fn) => {
  return (req, res, next) => {
    fn(req, res, next).catch(next);
  };
};

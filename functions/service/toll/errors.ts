class TollProviderError extends Error {
  statusCode: number;
  retryable: boolean;

  constructor(message: string, statusCode = 502, retryable = true) {
    super(message);
    this.statusCode = statusCode;
    this.retryable = retryable;
  }
}

export {TollProviderError};

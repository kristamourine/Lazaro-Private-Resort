"""Errors for Lazaro Private Resort."""
from config import app
from flask import request


def _error(code, message):
    from app import render_template
    return render_template('error.html', code=code, message=message), code


@app.errorhandler(400)
def bad_request(e):
    return _error(400, getattr(e, 'description', None) or 'The request could not be processed.')


@app.errorhandler(403)
def forbidden(_):
    return _error(403, 'You do not have permission to open this page.')


@app.errorhandler(404)
def missing(_):
    return _error(404, 'The page or record you are looking for was not found.')


@app.errorhandler(413)
def too_large(_):
    return _error(413, 'That file is too large. Images must be 5 MB or smaller.')


@app.errorhandler(500)
def server_error(e):
    # Keep the friendly page, but leave a real traceback in the server log so
    # the next failure can be diagnosed without guessing from a screenshot.
    original = getattr(e, 'original_exception', None) or e
    app.logger.error('Unhandled server error on %s', request.full_path,
                     exc_info=(type(original), original, original.__traceback__))
    return _error(500, 'Something went wrong on our side. Your data was not changed. Please try again.')

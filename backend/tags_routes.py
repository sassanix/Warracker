# backend/tags_routes.py
import logging
import re

from flask import Blueprint, jsonify, request

from .auth_utils import token_required
from .db_handler import db_cursor

tags_bp = Blueprint('tags_bp', __name__)
logger = logging.getLogger(__name__)

_HEX_COLOR_RE = re.compile(r'^#[0-9A-Fa-f]{6}$')


def _format_tag(row):
    return {
        'id': row[0],
        'name': row[1],
        'color': row[2],
        'created_at': row[3].isoformat() if row[3] else None,
    }


def _validate_tag_input(name, color, *, allow_none_color=False):
    if not name:
        return "Tag name cannot be empty"
    if len(name) > 50:
        return "Tag name must not exceed 50 characters"
    if (color or not allow_none_color) and (not isinstance(color, str) or not _HEX_COLOR_RE.match(color)):
        return "Invalid color format. Use hex format (e.g., #FF5733)"
    return None


def _check_owned_tag(cur, tag_id, user_id, action):
    cur.execute('SELECT id, user_id FROM tags WHERE id = %s', (tag_id,))
    tag = cur.fetchone()
    if not tag:
        return jsonify({"error": "Tag not found"}), 404
    if tag[1] != user_id:
        return jsonify({"error": f"Permission denied to {action} this tag"}), 403
    return None


def _check_warranty_access(cur, warranty_id, user_id, is_admin, verb):
    cur.execute('SELECT id FROM warranties WHERE id = %s AND user_id = %s', (warranty_id, user_id))
    if cur.fetchone() is not None:
        return None
    if is_admin:
        cur.execute('SELECT id FROM warranties WHERE id = %s', (warranty_id,))
        if cur.fetchone() is not None:
            return None
        return jsonify({"error": "Warranty not found"}), 404
    return jsonify({"error": f"Warranty not found or you don't have permission to {verb} it"}), 404


@tags_bp.route('/tags', methods=['GET'])
@token_required
def get_tags():
    """Get tags owned by the requesting user."""
    try:
        with db_cursor(autocommit=True) as (cur, _):
            cur.execute(
                'SELECT id, name, color, created_at FROM tags WHERE user_id = %s ORDER BY name',
                (request.user['id'],),
            )
            return jsonify([_format_tag(row) for row in cur.fetchall()]), 200
    except Exception as e:
        logger.error(f"Error fetching tags: {e}")
        return jsonify({"error": "Failed to fetch tags"}), 500


@tags_bp.route('/tags', methods=['POST'])
@token_required
def create_tag():
    """Create a new tag owned by the requesting user."""
    try:
        user_id = request.user['id']
        data = request.json
        if not data or 'name' not in data:
            return jsonify({"error": "Tag name is required"}), 400

        name = data['name'].strip()
        color = data.get('color', '#808080')
        err = _validate_tag_input(name, color)
        if err:
            return jsonify({"error": err}), 400

        with db_cursor() as (cur, conn):
            cur.execute('SELECT id FROM tags WHERE name = %s AND user_id = %s', (name, user_id))
            if cur.fetchone():
                return jsonify({"error": "A tag with this name already exists for your account"}), 409
            cur.execute(
                'INSERT INTO tags (name, color, user_id) VALUES (%s, %s, %s) RETURNING id',
                (name, color, user_id),
            )
            tag_id = cur.fetchone()[0]
            conn.commit()
            return jsonify({"id": tag_id, "name": name, "color": color, "message": "Tag created successfully"}), 201
    except Exception as e:
        logger.error(f"Error creating tag: {e}")
        return jsonify({"error": "Failed to create tag"}), 500


@tags_bp.route('/tags/<int:tag_id>', methods=['PUT'])
@token_required
def update_tag(tag_id):
    """Update an existing tag owned by the requesting user."""
    user_id = request.user['id']
    data = request.get_json()
    new_name = data.get('name')
    new_color = data.get('color')

    err = _validate_tag_input(new_name, new_color, allow_none_color=True)
    if err:
        return jsonify({"error": err}), 400

    try:
        with db_cursor() as (cur, conn):
            denied = _check_owned_tag(cur, tag_id, user_id, 'update')
            if denied:
                return denied
            cur.execute(
                'SELECT id FROM tags WHERE name = %s AND id != %s AND user_id = %s',
                (new_name, tag_id, user_id),
            )
            if cur.fetchone():
                return jsonify({"error": "Another tag with this name already exists for your account"}), 409
            cur.execute(
                'UPDATE tags SET name = %s, color = %s, updated_at = NOW() '
                'WHERE id = %s RETURNING id, name, color',
                (new_name, new_color, tag_id),
            )
            updated = cur.fetchone()
            conn.commit()
            return jsonify({"id": updated[0], "name": updated[1], "color": updated[2]}), 200
    except Exception as e:
        logger.error(f"Error updating tag {tag_id}: {e}")
        return jsonify({"error": "Failed to update tag"}), 500


@tags_bp.route('/tags/<int:tag_id>', methods=['DELETE'])
@token_required
def delete_tag_endpoint(tag_id):
    """Delete a tag owned by the requesting user and its associations."""
    try:
        with db_cursor() as (cur, conn):
            denied = _check_owned_tag(cur, tag_id, request.user['id'], 'delete')
            if denied:
                return denied
            cur.execute('DELETE FROM warranty_tags WHERE tag_id = %s', (tag_id,))
            cur.execute('DELETE FROM tags WHERE id = %s', (tag_id,))
            conn.commit()
            return jsonify({"message": "Tag deleted successfully"}), 200
    except Exception as e:
        logger.error(f"Error deleting tag {tag_id}: {e}")
        return jsonify({"error": "Failed to delete tag"}), 500


@tags_bp.route('/warranties/<int:warranty_id>/tags', methods=['GET'])
@token_required
def get_warranty_tags(warranty_id):
    """Get tags associated with a specific warranty."""
    try:
        with db_cursor(autocommit=True) as (cur, _):
            denied = _check_warranty_access(
                cur, warranty_id, request.user['id'], request.user.get('is_admin', False), 'access'
            )
            if denied:
                return denied
            cur.execute('''
                SELECT t.id, t.name, t.color, t.created_at
                FROM tags t
                JOIN warranty_tags wt ON t.id = wt.tag_id
                WHERE wt.warranty_id = %s
                ORDER BY t.name
            ''', (warranty_id,))
            return jsonify([_format_tag(row) for row in cur.fetchall()]), 200
    except Exception as e:
        logger.error(f"Error fetching tags for warranty {warranty_id}: {e}")
        return jsonify({"error": "Failed to fetch tags for this warranty"}), 500


@tags_bp.route('/warranties/<int:warranty_id>/tags', methods=['POST'])
@token_required
def add_tags_to_warranty(warranty_id):
    """Replace tags on a warranty with tags owned by the requesting user."""
    try:
        user_id = request.user['id']
        data = request.json
        if not data or 'tag_ids' not in data:
            return jsonify({"error": "tag_ids array is required"}), 400
        tag_ids = data['tag_ids']
        if not isinstance(tag_ids, list):
            return jsonify({"error": "tag_ids must be an array of tag IDs"}), 400

        with db_cursor() as (cur, conn):
            denied = _check_warranty_access(
                cur, warranty_id, user_id, request.user.get('is_admin', False), 'modify'
            )
            if denied:
                return denied

            if tag_ids:
                cur.execute(
                    'SELECT id FROM tags WHERE id = ANY(%s) AND user_id = %s',
                    (tag_ids, user_id),
                )
                found_ids = {row[0] for row in cur.fetchall()}
                for tid in tag_ids:
                    if tid not in found_ids:
                        conn.rollback()
                        return jsonify({"error": f"Tag with ID {tid} not found or not owned by you"}), 404

            cur.execute('DELETE FROM warranty_tags WHERE warranty_id = %s', (warranty_id,))
            if tag_ids:
                placeholders = ', '.join(['(%s, %s)'] * len(tag_ids))
                params = [val for tid in tag_ids for val in (warranty_id, tid)]
                cur.execute(f'INSERT INTO warranty_tags (warranty_id, tag_id) VALUES {placeholders}', params)
            conn.commit()
            return jsonify({"message": "Tags updated successfully"}), 200
    except Exception as e:
        logger.error(f"Error updating tags for warranty {warranty_id}: {e}")
        return jsonify({"error": "Failed to update tags"}), 500
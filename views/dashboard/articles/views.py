from datetime import datetime
import os
import logging
from math import ceil
from bs4 import BeautifulSoup
import re

from flask.views import MethodView
from flask import jsonify, render_template, session, redirect, url_for, request, flash
from sqlalchemy import or_
from sqlalchemy.orm import load_only

from components.models.category import Category
from components.models.tags import Tag
from components.decorators.db import get_session
from components.decorators.auth import login_required
from components.models.article import Article

from utils.image_processor import generate_article_preview, save_preview_image, preview_image_path
from utils.html_sanitizer import sanitize_rich_html
from utils.search import add_article_to_index, delete_article_from_index
from services.indexnow import notify_indexnow
from services.research_data import (
    build_research_form_context, parse_research_form, sync_article_research,
)
from utils.seo import article_public_url
from services.historical_access import article_manageable, article_visible

from setting import config

logger = logging.getLogger(__name__)


def _generate_preview_if_requested(title, current_preview=None, removed=False):
    """Create a neutral local cover only when the editor explicitly kept the option on."""
    if current_preview or removed or not request.form.get("generate_preview"):
        return current_preview
    try:
        return generate_article_preview(title)
    except (OSError, ValueError) as exc:
        logger.warning("Failed to generate article preview: %s", exc, exc_info=True)
        flash("Не удалось создать автоматическое превью; статья сохранится без него.", "warning")
        return None

def generate_unique_slug(db_session, base_slug, counter=1):
    """
    Генерирует уникальный слаг, добавляя суффиксы (-1, -2 и т.д.), если основной слаг занят.
    """
    original_slug = base_slug

    while True:
        if not Article.check_slug(db_session=db_session, slug=base_slug):
            return base_slug

        # Если занят — увеличиваем счётчик
        base_slug = f"{original_slug}-{counter}"
        counter += 1

def process_tags_from_string(db_session, tags_str: str):
    """Use the same batched tag resolver for article creation and editing."""
    return Tag.resolve_many(db_session, tags_str)


def get_form_context(db_session, article=None, *, actor=None) -> dict:
    """Возвращает контекст для рендеринга формы статьи."""
    categories = db_session.query(Category).all()
    category_choices = [('', 'Без раздела')] + [(c.id, c.name) for c in categories]
    tags = db_session.query(Tag).all()
    context = {
        'categories': category_choices,
        'tags': tags,
        'article': article,
    }
    form = request.form if request.method == "POST" else None
    context.update(build_research_form_context(db_session, article, form, actor=actor))
    return context

def is_empty_html(html: str) -> bool:
    if not html:
        return True

    text = BeautifulSoup(html, "html.parser").get_text(" ")

    text = text.replace("\xa0", " ")
    text = re.sub(r"\s+", "", text)

    return text == ""

def _parse_article_form(db_session, article=None):
    """Use the same validation rules for both write routes."""
    title = request.form.get("title", "").strip()
    raw_content = request.form.get("content", "")
    # Metadata-only edits must not reserialize inherited markup. Changed input
    # still goes through the normal sanitizer, and public rendering is sanitized.
    content = raw_content if article is not None and raw_content == article.content else sanitize_rich_html(raw_content.strip())
    slug = request.form.get("slug", "").strip()
    status = request.form.get("status", "published")
    if status not in {"published", "draft", "deleted"}:
        raise ValueError("Неизвестный статус статьи.")
    if not title or not slug:
        raise ValueError("Заголовок и слаг обязательны")
    if len(title) > 255 or len(slug) > 255:
        raise ValueError("Заголовок и слаг не должны превышать 255 символов.")
    if status == "published" and is_empty_html(content):
        raise ValueError("Нельзя опубликовать статью без содержимого.")
    category_id = request.form.get("category_id")
    if category_id:
        try:
            category_id = int(category_id)
        except ValueError:
            raise ValueError("Некорректный раздел статьи.") from None
        if db_session.get(Category, category_id) is None:
            raise ValueError("Раздел статьи не найден.")
    else:
        category_id = None

    commemoration_date = None
    date_value = request.form.get("commemoration_date")
    if date_value:
        try:
            commemoration_date = datetime.strptime(date_value, "%Y-%m-%d").date()
        except ValueError:
            flash("Неверный формат даты поминовения", "warning")
            commemoration_date = article.commemoration_date if article else None
    return dict(
        title=title, content=content, slug=slug, category_id=category_id,
        status=status, commemoration_date=commemoration_date,
        commemoration_type=request.form.get("commemoration_type") or None,
    )


def _prepare_preview(title, current_preview=None):
    """Stage a new uniquely named image; old images remain available to revisions."""
    removed = bool(request.form.get("remove_preview"))
    uploaded = request.files.get("preview")
    if uploaded and uploaded.filename:
        return save_preview_image(uploaded)
    return _generate_preview_if_requested(
        title, None if removed else current_preview, removed=removed
    )


def _discard_new_preview(filename, original=None):
    if filename and filename != original:
        try:
            os.remove(preview_image_path(filename))
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            logger.warning("Не удалось удалить несохранённое превью", exc_info=True)


def _post_commit_operation(operation, *args):
    """External operations cannot undo an already committed article."""
    try:
        operation(*args)
    except Exception:
        logger.warning("Внешняя операция после сохранения статьи не выполнена", exc_info=True)
        flash("Статья сохранена, но обновление поисковых данных не выполнено.", "warning")


def _article_form_response(db_session, current_user, article, message, status):
    flash(message, "error")
    context = get_form_context(db_session, article=article, actor=current_user)
    context.update(current_user=current_user, article=article)
    return render_template("admin/articles/form.html", **context), status


class ArticlesListDashboardView(MethodView):
    @login_required
    @get_session
    def get(self, current_user, db_session):
        page = max(1, request.args.get('page', default=1, type=int))
        per_page = min(100, max(1, request.args.get('per_page', default=10, type=int)))
        sort = request.args.get('sort', default='title')
        order = request.args.get('order', default='asc')
        order = order if order in ('asc', 'desc') else 'asc'
        category_id = request.args.get('category_id', default=None, type=int)
        status_filter = request.args.get('status', default='all')
        
        status_for_query = None if status_filter == 'all' else status_filter

        current_category = Category.get_category(db_session, category_id)

        # === 1. Получаем подкатегории (всегда без пагинации) ===
        if current_category:
            subcategories = Category.get_subcategories(db_session, current_category.id)
        else:
            subcategories = db_session.query(Category).filter(
                Category.parent_id.is_(None)
            ).order_by(Category.name.asc()).all()

        # Статьи выбираются с LIMIT/OFFSET после учёта категорий в общей странице.
        articles_query = db_session.query(Article).filter(article_manageable(current_user))
        if current_category:
            # Внутри категории — статьи с category_id = current_category.id
            articles_query = articles_query.filter(Article.category_id == current_category.id)
        else:
            # В корне — только статьи БЕЗ категории
            articles_query = articles_query.filter(Article.category_id.is_(None))
        if status_for_query:
            articles_query = articles_query.filter(Article.status == status_for_query)

        sort_column = {
            'title': Article.title,
            'created_at': Article.created_at,
            'status': Article.status,
            'id': Article.id,
        }.get(sort, Article.id)
        sort = sort if sort in ('title', 'created_at', 'status', 'id') else 'id'
        order_columns = [
            sort_column.desc() if order == 'desc' else sort_column.asc()
        ]
        if sort_column is not Article.id:
            order_columns.append(
                Article.id.desc() if order == 'desc' else Article.id.asc()
            )
        articles_query = articles_query.order_by(*order_columns)

        article_count = articles_query.order_by(None).count()
        category_count = len(subcategories)
        total_items = category_count + article_count
        total_pages = ceil(total_items / per_page)
        start = (page - 1) * per_page
        paginated_items = [
            {'type': 'category', 'data': category}
            for category in subcategories[start:start + per_page]
        ]
        remaining = per_page - len(paginated_items)
        if remaining:
            articles = (
                articles_query.options(load_only(
                    Article.id, Article.title, Article.slug, Article.created_at,
                    Article.status, Article.category_id,
                ))
                .offset(max(0, start - category_count)).limit(remaining).all()
            )
            paginated_items.extend({'type': 'article', 'data': article} for article in articles)

        category_tree = Category.get_all_with_tree(db_session)
        
        return render_template(
            'admin/articles/list.html',
            current_user=current_user,
            category_tree=category_tree,
            current_category=current_category,
            subcategories=subcategories,
            items=paginated_items,
            total_items=total_items,
            pages=total_pages,
            page=page,
            per_page=per_page,
            sort=sort,
            order=order,
            status_filter=status_filter
        )
 
class ArticleCreateDashboardView(MethodView):
    @login_required
    @get_session
    def get(self, current_user, db_session):
        # Получаем категории и теги для выпадающих списков (если нужны в шаблоне)
        context = get_form_context(db_session, actor=current_user)
        context['current_user'] = current_user
        return render_template('admin/articles/form.html', **context)
    
    @login_required
    @get_session
    def post(self, current_user, db_session):
        preview_url = None
        try:
            fields = _parse_article_form(db_session)
            research_payload = parse_research_form(request.form)
            preview_url = _prepare_preview(fields["title"])
            new_article = Article.create_with_tags_and_preview(
                db_session=db_session,
                author_id=current_user.id,
                tags_str=request.form.get("tags", ""),
                preview_url=preview_url,
                commit=False,
                **fields,
            )
            sync_article_research(db_session, new_article, research_payload, actor=current_user)
            db_session.commit()
        except Exception as exc:
            db_session.rollback()
            _discard_new_preview(preview_url)
            if isinstance(exc, ValueError):
                return _article_form_response(db_session, current_user, None, str(exc), 400)
            logger.exception("Failed to create article")
            return _article_form_response(db_session, current_user, None, "Ошибка при создании статьи", 500)

        if fields["status"] == "published":
            _post_commit_operation(lambda: notify_indexnow([article_public_url(new_article)]))
        _post_commit_operation(add_article_to_index, new_article)
        flash("Статья успешно создана", "success")
        return redirect(url_for("admin.articles_list"))


class ArticleEditDashboardView(MethodView):
    @login_required
    @get_session
    def get(self, current_user, db_session, article_id):
        article = Article.get_by_id(db_session, article_id)
        if not article:
            flash("Статья не найдена", "error")
            return redirect(url_for('admin.articles_list'))

        context = get_form_context(db_session, article=article, actor=current_user)
        context['current_user'] = current_user
        return render_template('admin/articles/form.html', **context)

    @login_required
    @get_session
    def post(self, current_user, db_session, article_id):
        article = Article.get_by_id(db_session, article_id)
        if not article:
            flash("Статья не найдена", "error")
            return redirect(url_for('admin.articles_list'))

        previous_public_url = (
            article_public_url(article) if article.status == "published" else None
        )

        original_preview = article.preview_image
        preview_url = original_preview
        try:
            fields = _parse_article_form(db_session, article)
            research_payload = parse_research_form(request.form)
            preview_url = _prepare_preview(fields["title"], original_preview)

            for name, value in fields.items():
                setattr(article, name, value)
            article.preview_image = preview_url
            article.tags = process_tags_from_string(db_session, request.form.get("tags", ""))
            sync_article_research(db_session, article, research_payload, actor=current_user)
            db_session.commit()
        except Exception as exc:
            db_session.rollback()
            _discard_new_preview(preview_url, original_preview)
            if isinstance(exc, ValueError):
                return _article_form_response(db_session, current_user, article, str(exc), 400)
            logger.exception("Failed to update article")
            return _article_form_response(db_session, current_user, article, "Ошибка при обновлении статьи", 500)

        # Keep original_preview on disk: historical snapshots can still reference it.
        _post_commit_operation(add_article_to_index, article)
        _post_commit_operation(lambda: notify_indexnow(
            ([previous_public_url] if previous_public_url else [])
            + ([article_public_url(article)] if fields["status"] == "published" else [])
        ))
        flash("Статья успешно обновлена", "success")
        return redirect(url_for("admin.articles_list"))


class ArticleDeleteDashboardView(MethodView):
    @login_required
    @get_session
    def post(self, current_user, db_session, article_id):
        article = Article.get_by_id(db_session, article_id)
        if not article:
            flash("Статья не найдена", "error")
            return redirect(url_for('admin.articles_list'))

        previous_public_url = (
            article_public_url(article) if article.status == "published" else None
        )
        article.status = "deleted"
        
        try:
            db_session.commit()
        except Exception:
            db_session.rollback()
            logger.exception("Failed to delete article")
            flash("Ошибка при удалении статьи", "error")
        else:
            _post_commit_operation(delete_article_from_index, article_id)
            _post_commit_operation(notify_indexnow, [previous_public_url] if previous_public_url else [])
            flash("Статья успешно удалена", "success")

        return redirect(url_for('admin.articles_list'))

    
class ArticleCheckSlugDashboardView(MethodView):
    @login_required
    @get_session
    def get(self, current_user, db_session):
        base_slug = request.args.get('slug')
        exists = Article.check_slug(db_session=db_session, slug=base_slug)

        if not exists:
            return jsonify({'unique': True})
        
        suggested_slug = generate_unique_slug(db_session=db_session, base_slug=base_slug)
        return jsonify({
            'unique': False,
            'suggested_slug': suggested_slug
        })


class ArticleRelationSearchDashboardView(MethodView):
    """Small paginated endpoint for the related-article Select2 control."""

    @login_required
    @get_session
    def get(self, current_user, db_session):
        query_text = (request.args.get("q") or "").strip()[:120]
        page = max(1, request.args.get("page", default=1, type=int))
        current_article_id = request.args.get("article_id", type=int)
        page_size = 20

        articles = db_session.query(Article.id, Article.title).filter(
            article_visible(current_user)
        )
        if current_article_id:
            articles = articles.filter(Article.id != current_article_id)
        if query_text:
            escaped = (
                query_text.replace("\\", "\\\\")
                .replace("%", "\\%")
                .replace("_", "\\_")
            )
            pattern = f"%{escaped}%"
            articles = articles.filter(or_(
                Article.title.ilike(pattern, escape="\\"),
                Article.slug.ilike(pattern, escape="\\"),
            ))

        rows = (
            articles.order_by(Article.title.asc(), Article.id.asc())
            .offset((page - 1) * page_size)
            .limit(page_size + 1)
            .all()
        )
        return jsonify({
            "results": [{"id": row.id, "text": row.title} for row in rows[:page_size]],
            "pagination": {"more": len(rows) > page_size},
        })


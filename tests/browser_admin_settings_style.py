"""Computed styles on the existing authenticated admin routes, not screenshots alone."""


def assert_settings_ui(page, *, expect_lists=False, expect_checkboxes=False, expect_header_action=False, scope=".admin-page"):
    info=page.locator(scope).evaluate(r'''root => {
      const visible=e=>e.getClientRects().length && !e.closest('[hidden]');
      const css=e=>getComputedStyle(e), box=e=>e.getBoundingClientRect();
      const lists=[...root.querySelectorAll('ul,ol')].filter(visible);
      const links=[...root.querySelectorAll('a[href]')].filter(visible);
      const controls=[...root.querySelectorAll('input[type=checkbox]')].filter(visible);
      const rgb=value=>value.match(/[\d.]+/g)?.map(Number)||[];
      const luminance=channels=>channels.slice(0,3).map(v=>v/255).map(v=>v<=.04045?v/12.92:((v+.055)/1.055)**2.4)
        .reduce((sum,v,i)=>sum+v*[.2126,.7152,.0722][i],0);
      const ratio=e=>{
        let parent=e,background=[];
        while(parent){background=rgb(css(parent).backgroundColor);if(background.length>=3&&background[3]!==0)break;parent=parent.parentElement;}
        const a=luminance(rgb(css(e).color)),b=luminance(background);
        return (Math.max(a,b)+.05)/(Math.min(a,b)+.05);
      };
      const action=root.querySelector('.admin-page__actions');
      const heading=root.querySelector('.admin-page__heading');
      return {scope:root.classList.contains('admin-settings-page'), width:innerWidth,
        overflow:document.documentElement.scrollWidth>innerWidth+1,
        lists:lists.length, badLists:lists.filter(e=>css(e).listStyleType!=='none'||
          [...e.children].some(li=>box(li).left<box(e).left-1 || box(li).right>box(e).right+1 || parseFloat(css(li).paddingInlineStart)<8)).length,
        badLinks:links.filter(e=>!e.matches('.admin-link,.btn') || css(e).color==='rgb(0, 0, 238)' || (e.matches('.admin-link') && ratio(e)<4.5)).length,
        controls:controls.length, badControls:controls.filter(e=>!e.labels?.length || !e.closest('.admin-check-control') ||
          box(e.closest('.admin-check-control')).height<44 || box(e).width<18 || css(e).accentColor==='auto').length,
        headerAction:!!action&&!heading.contains(action)&&
          (box(action).left>=box(heading).right+8||box(action).top>=box(heading).bottom+8),
        rawParagraphs:[...root.querySelectorAll('.admin-card__body.admin-stack')].filter(visible).filter(e=>parseFloat(css(e).rowGap)<12).length,
        joinedForms:[...root.querySelectorAll('.admin-settings-form')].filter(visible).filter(e=>parseFloat(css(e).rowGap)<12).length
      };
    }''')
    assert info['scope'] and not info['overflow'] and not info['badLists'] and not info['badLinks'] and not info['badControls'] and not info['rawParagraphs'] and not info['joinedForms'],info
    if expect_lists:assert info['lists']>0,info
    if expect_checkboxes:assert info['controls']>0,info
    if expect_header_action:assert info['headerAction'],info
    print('Admin settings computed styles:',info,flush=True)

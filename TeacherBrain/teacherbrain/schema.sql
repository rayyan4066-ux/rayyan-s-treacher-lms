create table if not exists users(id integer primary key,email text unique,name text,password text,google text unique,role text default 'student');
create table if not exists courses(id integer primary key,owner integer references users,title text,description text);
create table if not exists roster(course integer references courses,student integer references users,primary key(course,student));
create table if not exists items(id integer primary key,course integer references courses,kind text,title text,body text,video text,due text,options text,answer text,filename text);
create table if not exists files(item integer primary key references items,data blob);
create table if not exists results(item integer references items,student integer references users,response text,score integer,feedback text,submitted text default current_timestamp,primary key(item,student));
create table if not exists events(actor integer references users,action text,created text default current_timestamp);
create table if not exists attendance(course integer references courses,student integer references users,day text,status text check(status in ('Present','Late','Excused','Absent')),primary key(course,student,day));
create table if not exists class_links(course integer primary key references courses,url text);
create index if not exists roster_student on roster(student,course);
create index if not exists items_course on items(course,kind);
create index if not exists course_owner on courses(owner);
create index if not exists result_student on results(student,item);
create table if not exists limits(bucket text primary key, expires integer, hits integer);
create table if not exists challenges(id text primary key, email text, purpose text,digest text,payload text,expires integer,tries integer default 0);
create table if not exists versions(uid integer primary key references users,version integer not null);
create view if not exists student_stats as
select e.*,u.name,u.email,
coalesce(a.present,0) present,coalesce(a.total,0) total,
coalesce(r.graded,0) graded,coalesce(r.points,0) points, coalesce(r.lessons,0) lessons,
coalesce(r.submissions,0) submissions,r.accuracy
from roster e join users u on e.student=u.id
left join (select course,student,sum(status in ('Present','Late')) present,sum(status!='Excused') total from attendance group by course,student) a using(course,student)
left join (select i.course,r.student,count(score) graded,sum(score) points,sum(i.kind='Lesson') lessons,sum(i.kind='Assignment') submissions,
round(avg(case when i.kind='Quiz' then score end)) accuracy from results r join items i on r.item=i.id group by i.course,r.student) r using(course,student);
